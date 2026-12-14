#!/usr/bin/env python3
"""
Stažení reanalýzy ERA5-Land z Copernicus Climate Data Store (CDS) pro Jihomoravský kraj
a agregace na DENNÍ a TÝDENNÍ krok (týden začíná v pondělí).

Zdroj: Copernicus Climate Change Service (C3S), ERA5-Land hourly data from 1950 to present
       https://cds.climate.copernicus.eu/datasets/reanalysis-era5-land
       Muñoz-Sabater, J. et al. (2021): ERA5-Land: a state-of-the-art global reanalysis
       dataset for land applications. Earth System Science Data, 13, 4349–4383.

Příprava (jednorázově):
    1. Zaregistruj se na https://cds.climate.copernicus.eu a přihlas se.
    2. Na stránce datasetu ERA5-Land (záložka Download) odsouhlas licenci.
    3. Do souboru  %USERPROFILE%\\.cdsapirc  (Windows) nebo  ~/.cdsapirc  ulož:
           url: https://cds.climate.copernicus.eu/api
           key: <tvůj Personal Access Token z profilu na CDS>
    4. pip install cdsapi xarray netCDF4 pandas

Použití:
    python data_cds.py                 # posledních 10 let
    python data_cds.py --years 30      # jiný počet let
    python data_cds.py --workers 2     # počet souběžných požadavků na CDS

Stahuje se po měsících (2 požadavky na měsíc: okamžité a akumulované veličiny).
Požadavky čekají na CDS ve frontě, celé stažení může trvat několik hodin.
Stažené soubory zůstávají v <out>/cds/, po přerušení stačí skript spustit znovu.

Výstup:
    <out>/denni_data_raw.csv      - denní data pro všechny buňky ERA5-Land
    <out>/tydenni_data.csv        - týdenní agregace po buňkách
    <out>/tydenni_data_kraj.csv   - týdenní průměr přes všechny buňky

Poznámky:
    - Dny jsou v UTC (ERA5-Land je v UTC), pro týdenní krok to nevadí.
    - Referenční evapotranspirace ET0 se počítá podle FAO-56 (Penman–Monteith, denní krok).
    - Relativní vlhkost se počítá z teploty a teploty rosného bodu (Magnusova rovnice).
"""

import argparse
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

DATASET = "reanalysis-era5-land"

# Obdélník kolem kraje [sever, západ, jih, východ] – zahrnuje i okolí mimo kraj!
# Hranice jsou na násobcích 0,1°, takže vznikne mřížka 11 x 17 = 187 buněk.
AREA = [49.6, 16.0, 48.6, 17.6]

# Okamžité veličiny (hodnota v danou hodinu)
OKAMZITE = [
    "2m_temperature",                 # t2m   [K]
    "2m_dewpoint_temperature",        # d2m   [K]
    "10m_u_component_of_wind",        # u10   [m/s]
    "10m_v_component_of_wind",        # v10   [m/s]
    "surface_pressure",               # sp    [Pa]
    "volumetric_soil_water_layer_1",  # swvl1 [m3/m3], 0–7 cm
    "volumetric_soil_water_layer_2",  # swvl2 [m3/m3], 7–28 cm
    "volumetric_soil_water_layer_3",  # swvl3 [m3/m3], 28–100 cm
]
# Akumulované veličiny (v ERA5-Land se sčítají od 00 UTC; hodnota v 00 UTC = součet za předchozí den)
AKUMULOVANE = [
    "total_precipitation",                # tp   [m]
    "surface_solar_radiation_downwards",  # ssrd [J/m2]
]
SKUPINY = {"okamzite": OKAMZITE, "akumulovane": AKUMULOVANE}


# ---------------------------------------------------------------------------
# Stahování
# ---------------------------------------------------------------------------

def seznam_mesicu(years):
    """Seznam (rok, měsíc) za posledních `years` let, končí posledním celým měsícem.

    ERA5-Land vychází se zpožděním cca 5 dní, proto se na začátku měsíce
    vynechá i měsíc předchozí.
    """
    dnes = date.today()
    posun = 1 if dnes.day > 7 else 2
    konec = pd.Period(dnes, freq="M") - posun
    start = konec - int(round(12 * years)) + 1
    return [(p.year, p.month) for p in pd.period_range(start, konec, freq="M")]


def stahni_mesic(rok, mesic, skupina, cds_dir):
    """Stáhne jeden měsíc jedné skupiny proměnných do NetCDF (pokud ještě není stažený)."""
    import cdsapi

    soubor = cds_dir / f"era5land_{skupina}_{rok}_{mesic:02d}.nc"
    if soubor.exists():
        return soubor, "z cache"

    pocet_dni = pd.Period(f"{rok}-{mesic:02d}").days_in_month
    request = {
        "variable": SKUPINY[skupina],
        "year": str(rok),
        "month": f"{mesic:02d}",
        "day": [f"{d:02d}" for d in range(1, pocet_dni + 1)],
        "time": [f"{h:02d}:00" for h in range(24)],
        "data_format": "netcdf",
        "download_format": "unarchived",
        "area": AREA,
    }
    docasny = soubor.with_suffix(".part")
    cdsapi.Client(quiet=True, progress=False).retrieve(DATASET, request).download(str(docasny))

    # CDS někdy vrátí ZIP (více NetCDF souborů) i při "unarchived"
    if zipfile.is_zipfile(docasny):
        with zipfile.ZipFile(docasny) as z:
            nc = [n for n in z.namelist() if n.endswith(".nc")]
            dsy = []
            for n in nc:
                z.extract(n, cds_dir / "tmp")
                dsy.append(xr.open_dataset(cds_dir / "tmp" / n).load())
        xr.merge(dsy, compat="override").to_netcdf(soubor)
        docasny.unlink()
    else:
        docasny.rename(soubor)
    return soubor, "staženo"


def stahni_vse(mesice, cds_dir, workers):
    ulohy = [(r, m, s) for r, m in mesice for s in SKUPINY]
    hotovo = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = {ex.submit(stahni_mesic, r, m, s, cds_dir): (r, m, s) for r, m, s in ulohy}
        for f in as_completed(futures):
            r, m, s = futures[f]
            hotovo += 1
            try:
                _, stav = f.result()
                print(f"[{hotovo}/{len(ulohy)}] {r}-{m:02d} {s}: {stav}", flush=True)
            except Exception as e:  # noqa: BLE001 – vypiš a pokračuj, ostatní měsíce se stáhnou
                print(f"[{hotovo}/{len(ulohy)}] {r}-{m:02d} {s}: CHYBA {e}", flush=True)


# ---------------------------------------------------------------------------
# Zpracování na denní data
# ---------------------------------------------------------------------------

def otevri(soubor):
    """Otevře NetCDF z CDS a sjednotí názvy souřadnic."""
    ds = xr.open_dataset(soubor)
    if "valid_time" in ds.dims or "valid_time" in ds.coords:
        ds = ds.rename({"valid_time": "time"})
    return ds.drop_vars([v for v in ("number", "expver") if v in ds.variables])


def denni_okamzite(ds):
    """Denní statistiky z hodinových okamžitých veličin."""
    t = ds["t2m"] - 273.15
    td = ds["d2m"] - 273.15
    # relativní vlhkost z teploty a rosného bodu (Magnus, Alduchov & Eskridge 1996)
    rh = 100 * np.exp(17.625 * td / (243.04 + td)) / np.exp(17.625 * t / (243.04 + t))
    vitr = np.sqrt(ds["u10"] ** 2 + ds["v10"] ** 2)
    d = lambda x: x.resample(time="1D")  # noqa: E731
    return xr.Dataset({
        "temperature_2m_mean": d(t).mean(),
        "temperature_2m_min": d(t).min(),
        "temperature_2m_max": d(t).max(),
        "dewpoint_2m_mean": d(td).mean(),
        "relative_humidity_2m_mean": d(rh).mean(),
        "wind_speed_10m_mean_ms": d(vitr).mean(),
        "surface_pressure_mean": d(ds["sp"] / 1000).mean(),  # kPa
        "soil_moisture_0_to_7cm_mean": d(ds["swvl1"]).mean(),
        "soil_moisture_7_to_28cm_mean": d(ds["swvl2"]).mean(),
        "soil_moisture_28_to_100cm_mean": d(ds["swvl3"]).mean(),
        "pocet_hodin": d(t).count(),
    })


def denni_akumulovane(ds):
    """Denní součty akumulovaných veličin: hodnota v 00 UTC dne D+1 = součet za den D."""
    o = ds.sel(time=ds["time"].dt.hour == 0)
    o = o.assign_coords(time=o["time"] - np.timedelta64(1, "D"))
    return xr.Dataset({
        "precipitation_sum": o["tp"] * 1000,          # m -> mm
        "shortwave_radiation_sum": o["ssrd"] / 1e6,   # J/m2 -> MJ/m2
    })


def na_tabulku(ds):
    df = ds.to_dataframe().reset_index()
    df["time"] = pd.to_datetime(df["time"]).dt.normalize()
    df["latitude"] = df["latitude"].round(2)
    df["longitude"] = df["longitude"].round(2)
    return df


def et0_fao56(df):
    """Referenční evapotranspirace ET0 [mm/den] podle FAO-56 (Allen et al. 1998), rovnice 6.

    Vstupy: Tmax, Tmin, rosný bod [°C], rychlost větru v 10 m [m/s], globální záření
    [MJ/m2/den], tlak [kPa], zeměpisná šířka [°] a den v roce. Tok tepla do půdy G = 0.
    """
    tmax, tmin = df["temperature_2m_max"], df["temperature_2m_min"]
    t = (tmax + tmin) / 2

    def e0(teplota):  # tlak nasycených par [kPa], rov. 11
        return 0.6108 * np.exp(17.27 * teplota / (teplota + 237.3))

    es = (e0(tmax) + e0(tmin)) / 2                   # rov. 12
    ea = e0(df["dewpoint_2m_mean"])                  # rov. 14
    delta = 4098 * e0(t) / (t + 237.3) ** 2          # rov. 13
    p = df["surface_pressure_mean"]
    gamma = 0.000665 * p                             # rov. 8
    u2 = df["wind_speed_10m_mean_ms"] * 4.87 / np.log(67.8 * 10 - 5.42)  # rov. 47

    # extraterestrické záření Ra, rov. 21–25
    phi = np.deg2rad(df["lat"])
    j = df["time"].dt.dayofyear
    dr = 1 + 0.033 * np.cos(2 * np.pi * j / 365)
    dekl = 0.409 * np.sin(2 * np.pi * j / 365 - 1.39)
    ws = np.arccos(-np.tan(phi) * np.tan(dekl))
    ra = 24 * 60 / np.pi * 0.0820 * dr * (ws * np.sin(phi) * np.sin(dekl)
                                          + np.cos(phi) * np.cos(dekl) * np.sin(ws))
    z = 293 / 0.0065 * (1 - (p / 101.3) ** (1 / 5.26))  # nadm. výška z tlaku, rov. 7
    rso = (0.75 + 2e-5 * z) * ra                     # rov. 37

    rs = df["shortwave_radiation_sum"]
    rns = (1 - 0.23) * rs                            # rov. 38
    rnl = (4.903e-9 * ((tmax + 273.16) ** 4 + (tmin + 273.16) ** 4) / 2
           * (0.34 - 0.14 * np.sqrt(ea))
           * (1.35 * np.clip(rs / rso, 0, 1) - 0.35))  # rov. 39
    rn = rns - rnl                                   # rov. 40

    et0 = ((0.408 * delta * rn + gamma * 900 / (t + 273) * u2 * (es - ea))
           / (delta + gamma * (1 + 0.34 * u2)))      # rov. 6
    return et0.clip(lower=0)


def zpracuj_denni(cds_dir, mesice):
    okamzite, akumulovane = [], []
    for r, m in mesice:
        f_ok = cds_dir / f"era5land_okamzite_{r}_{m:02d}.nc"
        f_ak = cds_dir / f"era5land_akumulovane_{r}_{m:02d}.nc"
        if not (f_ok.exists() and f_ak.exists()):
            raise FileNotFoundError(f"chybí stažená data pro {r}-{m:02d}, spusť skript znovu")
        with otevri(f_ok) as ds:
            okamzite.append(na_tabulku(denni_okamzite(ds.load())))
        with otevri(f_ak) as ds:
            akumulovane.append(na_tabulku(denni_akumulovane(ds.load())))

    klic = ["time", "latitude", "longitude"]
    ok = pd.concat(okamzite, ignore_index=True)
    ok = ok[ok["pocet_hodin"] == 24].drop(columns="pocet_hodin")
    ak = pd.concat(akumulovane, ignore_index=True).drop_duplicates(klic)
    df = ok.merge(ak, on=klic, how="inner")

    n0 = len(df)
    df = df.dropna()  # buňky mimo pevninu (moře/vodní plochy) a dny bez akumulace
    if len(df) < n0:
        print(f"Odstraněno {n0 - len(df)} řádků s chybějícími hodnotami.")

    df = df.rename(columns={"latitude": "lat", "longitude": "lon"})
    df["et0_fao_evapotranspiration"] = et0_fao56(df)
    df["wind_speed_10m_mean"] = df["wind_speed_10m_mean_ms"] * 3.6  # m/s -> km/h
    df.insert(0, "bod", [f"g_{a:.2f}_{b:.2f}" for a, b in zip(df["lat"], df["lon"])])
    df["grid_lat"] = df["lat"]
    df["grid_lon"] = df["lon"]
    return df.sort_values(["bod", "time"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Týdenní agregace
# ---------------------------------------------------------------------------

def tydenni_agregace(df):
    """Převede denní data jednoho bodu na týdenní (pondělí–neděle)."""
    df = df.set_index("time").sort_index()
    zareni_w = df["shortwave_radiation_sum"] * 1e6 / 86400  # MJ/m2/den -> W/m2
    t = df.resample("W-MON", label="left", closed="left")

    out = pd.DataFrame({
        "teplota_mean":   t["temperature_2m_mean"].mean(),
        "teplota_min":    t["temperature_2m_min"].min(),
        "teplota_max":    t["temperature_2m_max"].max(),
        "vlhkost_mean":   t["relative_humidity_2m_mean"].mean(),
        "srazky_suma":    t["precipitation_sum"].sum(min_count=1),
        "et0_suma":       t["et0_fao_evapotranspiration"].sum(min_count=1),
        "zareni_mean":    zareni_w.resample("W-MON", label="left", closed="left").mean(),
        "vitr_mean":      t["wind_speed_10m_mean"].mean(),
        "pudni_vlhkost_0_7cm":    t["soil_moisture_0_to_7cm_mean"].mean(),
        "pudni_vlhkost_7_28cm":   t["soil_moisture_7_to_28cm_mean"].mean(),
        "pudni_vlhkost_28_100cm": t["soil_moisture_28_to_100cm_mean"].mean(),
        "pocet_dni":      t["temperature_2m_mean"].count(),
    })
    out["vodni_bilance"] = out["srazky_suma"] - out["et0_suma"]
    out = out[out["pocet_dni"] == 7]  # zahodí neúplné týdny
    return out.drop(columns="pocet_dni")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--years", type=float, default=10.0, help="kolik let zpět stáhnout (výchozí 10)")
    ap.add_argument("--workers", type=int, default=4, help="souběžné požadavky na CDS (výchozí 4)")
    ap.add_argument("--out", default="data", help="výstupní složka (výchozí: data)")
    ap.add_argument("--jen-zpracovat", action="store_true",
                    help="nic nestahovat, jen zpracovat už stažené soubory")
    args = ap.parse_args()

    if not args.jen_zpracovat and not (Path.home() / ".cdsapirc").exists():
        raise SystemExit(f"Chybí soubor {Path.home() / '.cdsapirc'} s API klíčem – viz návod na začátku skriptu.")

    out_dir = Path(args.out)
    cds_dir = out_dir / "cds"
    cds_dir.mkdir(parents=True, exist_ok=True)

    mesice = seznam_mesicu(args.years)
    print(f"ERA5-Land {mesice[0][0]}-{mesice[0][1]:02d} až {mesice[-1][0]}-{mesice[-1][1]:02d} "
          f"({len(mesice)} měsíců), oblast {AREA}")

    if not args.jen_zpracovat:
        stahni_vse(mesice, cds_dir, args.workers)

    print("\nZpracování na denní data ...")
    denni = zpracuj_denni(cds_dir, mesice)
    sloupce = ["bod", "lat", "lon", "time",
               "temperature_2m_mean", "temperature_2m_min", "temperature_2m_max",
               "dewpoint_2m_mean", "relative_humidity_2m_mean", "precipitation_sum",
               "et0_fao_evapotranspiration", "shortwave_radiation_sum", "wind_speed_10m_mean",
               "surface_pressure_mean", "soil_moisture_0_to_7cm_mean", "soil_moisture_7_to_28cm_mean",
               "soil_moisture_28_to_100cm_mean", "grid_lat", "grid_lon"]
    denni = denni[sloupce]
    denni.to_csv(out_dir / "denni_data_raw.csv", index=False)

    tydenni = []
    for bod, d in denni.groupby("bod"):
        t = tydenni_agregace(d)
        t.insert(0, "bod", bod)
        tydenni.append(t.reset_index().rename(columns={"time": "tyden_od"}))
    tyd = pd.concat(tydenni, ignore_index=True)
    tyd.to_csv(out_dir / "tydenni_data.csv", index=False)

    kraj = tyd.drop(columns="bod").groupby("tyden_od", as_index=False).mean()
    kraj.to_csv(out_dir / "tydenni_data_kraj.csv", index=False)

    rocni = denni.groupby(denni["time"].dt.year)["precipitation_sum"].sum() / denni["bod"].nunique()
    print("\nKontrola – průměrný roční úhrn srážek [mm]:", rocni.round(0).astype(int).to_dict())
    print(f"\nHotovo. Soubory jsou ve složce '{out_dir}':")
    print(f"  denni_data_raw.csv      ({len(denni)} řádků, {denni['bod'].nunique()} buněk)")
    print(f"  tydenni_data.csv        ({len(tyd)} řádků)")
    print(f"  tydenni_data_kraj.csv   ({len(kraj)} týdnů)")
    print("\nZdroj dat: Copernicus Climate Change Service, ERA5-Land (Muñoz-Sabater et al. 2021).")


if __name__ == "__main__":
    main()
