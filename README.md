# Určování vlhkosti půdy v Jihomoravském kraji z meteorologických dat

Semestrální projekt do předmětu **155YUSU Úvod do strojového učení v DPZ**.

Regresní model (náhodný les), který jen z meteorologických veličin a jejich kumulací
za předchozí týdny odhaduje týdenní **objemovou vlhkost půdy ve vrstvě 0–28 cm**
v buňkách mřížky 0,1° nad Jihomoravským krajem. Z odhadnuté vlhkosti se jako doplněk
určuje sucho pomocí anomálie půdní vlhkosti (SMA).

## Výsledky v kostce

| model | RMSE [m³/m³] | MAE [m³/m³] | R² |
|---|---|---|---|
| lineární regrese | 0,0200 | 0,0154 | 0,90 |
| Random Forest (výchozí parametry) | 0,0070 | 0,0046 | 0,987 |
| Random Forest (vyladěný) | **0,0063** | **0,0041** | **0,990** |

* Výsledky jsou na testovacích bodech; data se dělí prostorově, podle bodů mřížky.
* Nejdůležitějšími příznaky jsou kumulovaná vodní bilance (srážky − ET0) za 2, 4 a 8 týdnů.
* Sucho (SMA ≤ −1) určené z odhadu modelu se shoduje s referencí: accuracy 0,964, F1 0,892.

Celý postup, grafy a diskuse omezení jsou v notebooku [`sucho_jmk.ipynb`](sucho_jmk.ipynb).

## Obsah repozitáře

| soubor | popis |
|---|---|
| `sucho_jmk.ipynb` | hlavní notebook: průzkum dat, příprava příznaků, trénování, ladění a interpretace |
| `data_cds.py` | stažení hodinových dat ERA5-Land z Copernicus CDS a agregace na denní a týdenní krok |
| `landcover.py` | stažení CORINE Land Cover 2018 (CZ, AT, SK) a výpočet podílů tříd v buňkách mřížky |
| `data/tydenni_data.csv` | týdenní meteorologická data a vlhkost půdy po bodech mřížky (vstup notebooku) |
| `data/landcover_clc2018.csv` | podíly skupin tříd krajinného pokryvu v buňkách (vstup notebooku) |

Oba CSV soubory jsou v repozitáři, takže notebook jde spustit hned a bez stahování.
V repozitáři jsou i stažená surová data: měsíční soubory ERA5-Land v `data/cds/` a polygony
CORINE v `data/clc/`. Skripty je při dalším spuštění znovu nestahují.

## Spuštění

```bash
pip install numpy pandas scipy scikit-learn matplotlib jupyter
jupyter notebook sucho_jmk.ipynb
```

Ladění hyperparametrů trvá několik hodin. Nejlepší parametry jsou proto uložené v kódu
(`NEJLEPSI_PARAMETRY`) a při `LADIT = False` se ladění přeskočí.

## Vytvoření dat od začátku (volitelné)

### Meteorologie a vlhkost půdy: `data_cds.py`

1. Zaregistruj se na <https://cds.climate.copernicus.eu> a na stránce datasetu
   [ERA5-Land](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-land)
   (záložka *Download*) odsouhlas licenci.
2. Ulož přístupový klíč do `~/.cdsapirc` (na Windows `%USERPROFILE%\.cdsapirc`):
   ```
   url: https://cds.climate.copernicus.eu/api
   key: <Personal Access Token z profilu na CDS>
   ```
3. Spusť:
   ```bash
   pip install cdsapi xarray netCDF4 pandas
   python data_cds.py                # posledních 10 let, výstup do data/
   python data_cds.py --years 30     # jiný počet let
   python data_cds.py --workers 2    # počet souběžných požadavků na CDS
   ```

Data se stahují po měsících a požadavky čekají na CDS ve frontě, takže celé stažení trvá
řádově desítky hodin. Stažené soubory `.nc` se ukládají do `data/cds/`. Po přerušení stačí
skript spustit znovu a pokračuje tam, kde skončil. Výstupem jsou soubory `denni_data_raw.csv`,
`tydenni_data.csv` a `tydenni_data_kraj.csv`.

Období se počítá zpětně od dnešního data. Nově stažená data proto pokryjí jiné období
než data v repozitáři (11/2016–11/2026).

### Krajinný pokryv: `landcover.py`

```bash
pip install numpy pandas requests pillow
python landcover.py
```

Stáhne polygony CLC 2018 z národních služeb WFS (stažené polygony uloží do `data/clc/`)
a vytvoří `data/landcover_clc2018.csv`.

## Data a zdroje

* **ERA5-Land**: Copernicus Climate Change Service (C3S). Muñoz-Sabater, J. et al. (2021):
  ERA5-Land: a state-of-the-art global reanalysis dataset for land applications.
  *Earth System Science Data*, 13, 4349–4383.
  Mřížka 0,1° (11 × 17 = 187 buněk), hodinová data agregovaná na týdny (od pondělí).
  Referenční evapotranspirace ET0 se počítá podle FAO-56 (Penman–Monteith).
* **CORINE Land Cover 2018**: © EEA / Copernicus Land Monitoring Service. Data se stahují
  z národních služeb WFS: CENIA (ČR), Umweltbundesamt (Rakousko) a SAŽP (Slovensko).
* **Kategorie sucha**: McKee, T. B. et al. (1993); práh SMA ≤ −1 podle Evropské observatoře
  sucha (EDO, JRC).
