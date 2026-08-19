# geo600c-monitor

Loggar, läser ut och validerar en **IVT Geo 600C** bergvärmepump via den lokala
gatewayen (K30 RF / motsvarande RF-modul).

Tre saker:

- **Loggar** mätvärden till SQLite och ritar grafer över dem.
- **Läser ut** pumpens inställningar som en granskbar ögonblicksbild.
- **Validerar** inställningarna mot regler hämtade ur installationshandledningen,
  och rapporterar avvikelser med sidhänvisning.

Läser bara. Verktyget skriver aldrig till pumpen.

## Innan du börjar — läs det här

**Det finns inget officiellt API.** Bosch/IVT publicerar inget utvecklar-API för
HomeCom Easy eller IVT Anywhere II. Transporten här är
[`bosch-thermostat-client`](https://github.com/bosch-thermostat/bosch-thermostat-client-python),
ett reverse-engineerat community-bibliotek. Det kan sluta fungera vid en
firmwareuppdatering, och ingen supportutfästelse gäller.

**Verktyget är inte provkört mot en fysisk Geo 600C.** Regelmotorn och
lagringen är enhetstestade, men resurssökvägarna i `discovery.py` bygger på
bibliotekets kända mönster, inte på en verifierad skanning av just din pump.
Därför är arbetsflödet uppbyggt så att du granskar mappningen innan
valideringen får betyda något. En regel som saknar indata rapporteras som
`?` — aldrig som godkänd.

**Stöd för K30 RF är osäkert.** De äldre gateway-generationerna är väl
beprövade i biblioteket; K30 RF med IVT Anywhere II är nyare. Fungerar inte
den lokala anslutningen är molnvägen
([`bosch-homecom-hass`](https://github.com/serbanb11/bosch-homecom-hass))
alternativet.

## Installation

```bash
cd tools/geo600c-monitor
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## Uppgifter du behöver

| Uppgift | Var den finns |
|---|---|
| Gatewayens IP | I routerns klientlista |
| Access token | Klistermärke på värmepumpen, står som *password* |
| Lösenord | Det du själv satte i IVT-appen |

Lägg dem i en `.env` i den här mappen. Filen är gitignorerad och ska aldrig
committas:

```
BOSCH_HOST=192.168.1.42
BOSCH_ACCESS_TOKEN=xxxxxxxxxxxx
BOSCH_PASSWORD=ditt-app-lösenord
BOSCH_DEVICE=IVT
BOSCH_PROTOCOL=HTTP
```

## Arbetsflöde

### 1. Skanna pumpen och föreslå en mappning

```bash
geo600c discover
```

Skannar alla resurser, sparar ögonblicksbilden i databasen och skriver ett
förslag till `data/mapping.json`.

### 2. Granska mappningen

Det här steget går inte att hoppa över. `mapping.json` innehåller:

- `mapping` — den valda sökvägen per metrik
- `alternatives` — övriga träffar, med matchande mönster och tillförlitlighet
- `unmatched` — metriker inget mönster hittade

Kontrollera att värdena är rimliga. Ser `flow_temp` ut att vara 4 °C mitt i
vintern har den fastnat på fel sökväg — byt till en av alternativen.

### 3. Beskriv anläggningen

```bash
geo600c init-site
```

Fyll i `data/site.json`. Det här är sådant pumpen inte känner till:
huvudsäkring, om golvvärme finns, om alla kretsar är shuntade, om det sitter en
termostatisk blandningsventil på tappvarmvattnet.

### 4. Logga

```bash
geo600c poll --interval 300      # var femte minut tills du avbryter
geo600c poll --once              # en avläsning, för cron eller systemd
```

### 5. Validera och rita

```bash
geo600c settings                 # senast lästa inställningar och värden
geo600c validate                 # regelkörning mot senaste data
geo600c validate --json --save   # maskinläsbart, sparat i databasen
geo600c plot --days 7            # graf till data/geo600c.png
```

Exitkoder: `0` rent, `1` varningar, `2` fel. Med `--strict` räknas även regler
som inte kunde avgöras som fel — använd den i cron när mappningen är komplett,
så upptäcks en metrik som slutar komma in.

## Reglerna

| Id | Kontroll | Källa |
|---|---|---|
| R01 | Systemtryck värmebärare, 1,2–2,5 bar | Geo 600C §6.3 |
| R02 | Varmvattentemperatur mot legionella och skållning | Geo 600C §12.3.2 |
| R03 | Min. utetemperatur mot rimligt DVUT-spann | Idrifttagningsguiden |
| R04 | Bufferttank mot kretsarnas utförande | Geo 600C §12.3.3 |
| R05 | Bypass mot standardinstallationen | Geo 600C §12.3.2 |
| R06 | Rumsgivarens (TR120 RF) rimlighet | Geo 600C §7.1.2 |
| R07 | Eltillskottets effekt mot huvudsäkringen | Geo 600C §12.5 |
| R08 | Framledning mot golvvärmens gräns | Geo 600C §12.3.2 |
| R09 | Delta-T värmebärare | Erfarenhetsvärde |
| R10 | Delta-T köldbärare | Erfarenhetsvärde |
| R11 | Kompressorstarter per dygn | Erfarenhetsvärde |
| R12 | Utegivarens rimlighet | Geo 600C §12.5 |

Sidhänvisningarna går till den svenska installationshandledningen för Geo 600C
(6721840691, 2022/10). Regler märkta *Erfarenhetsvärde* är tumregler, inte krav
från tillverkaren — deras utslag är en uppmaning att titta närmare, inte ett
konstaterat fel.

## Lägga till en egen regel

Reglerna är rena funktioner över en uppslagning `metrik -> värde`, så de går att
testa utan värmepump:

```python
def _check_something(values):
    t = float(values["flow_temp"])
    return Outcome(Status.WARN, f"Framledningen {t:g} °C är hög.", t) if t > 55 \
        else Outcome(Status.PASS, f"Framledning {t:g} °C.", t)

Rule(
    id="R13",
    title="Framledningens tak",
    requires=("flow_temp",),
    expected="Under 55 °C",
    reference="Egen tumregel",
    check=_check_something,
)
```

Lägg den i `RULES` i `geo600c/rules.py`. Saknas någon av `requires` körs regeln
inte alls, den rapporteras som `?`.

## Tester

```bash
pip install -r requirements-dev.txt
python3 -m pytest
```

Testerna täcker regelmotorn vid gränsvärdena, mappningsförslagen och lagringen.
De behöver varken värmepump eller nätverk.

## Säkerhet

- Inloggningsuppgifter läses från miljön eller `.env`, aldrig från versionerad kod.
- `Config.__repr__` maskerar token och lösenord, så de inte hamnar i loggar.
- Ögonblicksbilder filtrerar bort UUID och lösenordsresurser innan de sparas.
- Verktyget använder aldrig gatewayens skrivväg.
