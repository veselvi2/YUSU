"""Stažení CORINE Land Cover 2018 (ČR, Rakousko, Slovensko) a výpočet podílů tříd v buňkách mřížky 0,1°.

Zdroje (národní služby WFS, data © EEA / Copernicus Land Monitoring Service 2018):
* ČR – CENIA:            https://gis.cenia.cz/geoserver/corine_land_cover_2018/wfs
* Slovensko – SAŽP:      https://geos.sazp.sk/geoserver/corine/wfs
* Rakousko – Umweltbundesamt GmbH (INSPIRE, haleconnect):
  https://haleconnect.com/ows/services/org.711.59e9c590-b054-4170-bd93-26cf8935103e_wfs

Postup:
1. ze tří služeb se stáhnou polygony CLC 2018 v obdélníku nad Jihomoravským krajem,
2. polygony se vykreslí do rastru 0,001° (cca 70 × 110 m, zhruba rozlišení CLC),
3. pro každou buňku mřížky ERA5-Land (0,1°) se spočítá podíl skupin tříd.

Výstup: data/landcover_clc2018.csv (jeden řádek na bod mřížky).
"""
import argparse
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from PIL import Image, ImageDraw

# středy buněk mřížky ERA5-Land (stejné jako v data_cds.py)
LAT_STREDY = np.round(np.arange(49.6, 48.55, -0.1), 2)
LON_STREDY = np.round(np.arange(16.0, 17.65, 0.1), 2)
KROK_MRIZKY = 0.1
PIXEL = 0.001  # velikost pixelu pomocného rastru [°]
PUL = KROK_MRIZKY / 2
OBDELNIK = (LAT_STREDY.min() - PUL, LON_STREDY.min() - PUL,   # lat_min, lon_min,
            LAT_STREDY.max() + PUL, LON_STREDY.max() + PUL)   # lat_max, lon_max

# služby GeoServer (GeoJSON): (adresa, vrstva, sloupec s kódem třídy, sloupec pro řazení)
GEOSERVER = {
    "cz": ("https://gis.cenia.cz/geoserver/corine_land_cover_2018/wfs",
           "corine_land_cover_2018:corine_clc18_CZ", "CODE_18", "objectid"),
    "sk": ("https://geos.sazp.sk/geoserver/corine/wfs", "corine:clc2018", "code_18", "id_sk"),
}
WFS_AT = "https://haleconnect.com/ows/services/org.711.59e9c590-b054-4170-bd93-26cf8935103e_wfs"
NS = {"gml": "http://www.opengis.net/gml/3.2", "lcv": "http://inspire.ec.europa.eu/schemas/lcv/4.0",
      "xlink": "http://www.w3.org/1999/xlink"}

# skupiny tříd CORINE (kódy úrovně 3)
SKUPINY = {
    "zastavba": ["111", "112", "121", "122", "123", "124", "131", "132", "133", "141", "142"],
    "orna_puda": ["211", "212", "213"],
    "vinice_sady": ["221", "222", "223"],
    # louky, pastviny a ostatní přírodní bezlesí (v kraji jen zlomky procent)
    "louky_pastviny": ["231", "321", "322", "323", "331", "332", "333", "334", "335"],
    # ostatní (heterogenní) zemědělské plochy: drobná políčka, zahrady, pole s remízky
    "zemedelstvi_ostatni": ["241", "242", "243", "244"],
    "les": ["311", "312", "313", "324"],
    "vody_mokrady": ["411", "412", "421", "422", "423", "511", "512", "521", "522", "523"],
}


def bbox_text(lat_min, lon_min, lat_max, lon_max):
    """Obdélník pro WFS 2.0 v EPSG:4326 (pořadí os lat, lon)."""
    return f"{lat_min:.2f},{lon_min:.2f},{lat_max:.2f},{lon_max:.2f},urn:ogc:def:crs:EPSG::4326"


def stahni_geoserver(url, vrstva, pole_kod, razeni, krok=2000):
    """Stáhni polygony z GeoServeru (GeoJSON) po stránkách. Vrátí seznam (kód, vnější hranice)."""
    polygony, start = [], 0
    while True:
        r = requests.get(url, params={
            "service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": vrstva,
            "outputFormat": "application/json", "srsName": "EPSG:4326", "bbox": bbox_text(*OBDELNIK),
            "sortBy": razeni, "count": krok, "startIndex": start,
        }, timeout=300)
        r.raise_for_status()
        prvky = r.json()["features"]
        for f in prvky:
            geom, kod = f["geometry"], str(f["properties"][pole_kod])
            casti = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
            polygony += [(kod, poly[0]) for poly in casti]  # jen vnější hranice (lon, lat)
        print(f"    staženo {start + len(prvky)} prvků")
        if len(prvky) < krok:
            return polygony
        start += krok


def stahni_rakousko(dlazdice=0.1, limit=5000):
    """Stáhni polygony z rakouské služby INSPIRE (GML) po dlaždicích. Vrátí seznam (kód, vnější hranice)."""
    lat_min, lon_min, lat_max, lon_max = OBDELNIK
    lat_max = min(lat_max, 49.05)  # Rakousko sahá jen k 49,02° s. š.
    polygony, videne = [], set()
    for la in np.arange(lat_min, lat_max, dlazdice):
        for lo in np.arange(lon_min, lon_max, dlazdice):
            r = requests.get(WFS_AT, params={
                "SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature",
                "TYPENAMES": "lcv:LandCoverUnit", "NAMESPACES": f"xmlns(lcv,{NS['lcv']})",
                "COUNT": limit, "BBOX": bbox_text(la, lo, la + dlazdice, lo + dlazdice),
            }, timeout=300)
            r.raise_for_status()
            jednotky = ET.fromstring(r.content).findall(".//lcv:LandCoverUnit", NS)
            assert len(jednotky) < limit, "dlaždice má příliš mnoho prvků, zmenši ji"
            for u in jednotky:
                uid = u.get(f"{{{NS['gml']}}}id")
                if uid in videne:  # polygon zasahující do více dlaždic
                    continue
                videne.add(uid)
                kod = u.find(".//lcv:LandCoverObservation/lcv:class", NS).get(f"{{{NS['xlink']}}}href")
                kod = kod.rstrip("/").split("/")[-1]
                for pos in u.findall(".//gml:exterior//gml:posList", NS):
                    cisla = np.array(pos.text.split(), dtype=float).reshape(-1, 2)
                    polygony.append((kod, cisla[:, ::-1].tolist()))  # (lat, lon) -> (lon, lat)
        print(f"    šířka {la:.2f}: {len(videne)} prvků")
    return polygony


def nacti_nebo_stahni(soubor, stahni):
    """Vrať polygony z mezipaměti `soubor`, nebo je stáhni funkcí `stahni` a ulož."""
    if soubor.exists():
        print(f"  {soubor} už existuje, nestahuji")
        return json.loads(soubor.read_text(encoding="utf-8"))
    polygony = stahni()
    soubor.write_text(json.dumps(polygony), encoding="utf-8")
    return polygony


def plocha_kruhu(kruh):
    """Plocha uzavřeného kruhu souřadnic (Gaussův vzorec), v °²."""
    x, y = np.asarray(kruh).T
    return 0.5 * abs(np.dot(x, np.roll(y, 1)) - np.dot(y, np.roll(x, 1)))


def rasterizuj(polygony):
    """Vykresli polygony do rastru; hodnota pixelu = index skupiny + 1 (0 = bez dat)."""
    kod_na_index = {k: i + 1 for i, kody in enumerate(SKUPINY.values()) for k in kody}
    lat_min, lon_min, lat_max, lon_max = OBDELNIK
    sirka = round((lon_max - lon_min) / PIXEL)
    vyska = round((lat_max - lat_min) / PIXEL)

    # Vykreslují se jen vnější hranice polygonů, od největšího po nejmenší.
    # Díra v polygonu je v CLC vždy vyplněná menším polygonem, který se vykreslí později.
    serazene = sorted(polygony, key=lambda p: -plocha_kruhu(p[1]))
    img = Image.new("L", (sirka, vyska), 0)
    kresli = ImageDraw.Draw(img)
    for kod, kruh in serazene:
        body = [((lon - lon_min) / PIXEL, (lat_max - lat) / PIXEL) for lon, lat in kruh]
        kresli.polygon(body, fill=kod_na_index.get(kod, 0))
    return np.array(img)


def podily_v_bunkach(rastr):
    """Spočítej pro každou buňku mřížky podíl skupin a podíl plochy pokryté daty."""
    n = round(KROK_MRIZKY / PIXEL)  # pixelů na stranu buňky
    radky = []
    for i, lat in enumerate(LAT_STREDY):
        for j, lon in enumerate(LON_STREDY):
            blok = rastr[i * n:(i + 1) * n, j * n:(j + 1) * n]
            s_daty = blok > 0
            radek = {"bod": f"g_{lat:.2f}_{lon:.2f}", "pokryti_daty": s_daty.mean()}
            for k, skupina in enumerate(SKUPINY, start=1):
                radek[f"lc_{skupina}"] = (blok == k).sum() / s_daty.sum() if s_daty.any() else np.nan
            radky.append(radek)
    return pd.DataFrame(radky)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--out", default="data", help="výstupní složka")
    args = p.parse_args()
    out = Path(args.out)
    (out / "clc").mkdir(parents=True, exist_ok=True)

    polygony = []
    for stat, (url, vrstva, pole_kod, razeni) in GEOSERVER.items():
        print(f"{stat}:")
        polygony += nacti_nebo_stahni(out / "clc" / f"clc2018_{stat}.json",
                                      lambda: stahni_geoserver(url, vrstva, pole_kod, razeni))
    print("at:")
    polygony += nacti_nebo_stahni(out / "clc" / "clc2018_at.json", stahni_rakousko)
    print(f"polygonů celkem: {len(polygony)}")

    rastr = rasterizuj(polygony)
    np.save(out / "clc" / "clc2018_rastr.npy", rastr)
    df = podily_v_bunkach(rastr)
    df.to_csv(out / "landcover_clc2018.csv", index=False)

    print(f"\nuloženo {out / 'landcover_clc2018.csv'}: {len(df)} bodů")
    print(f"pokrytí buněk daty: min {df['pokryti_daty'].min():.1%}, "
          f"bodů pod 99 %: {(df['pokryti_daty'] < 0.99).sum()}")
    print("\nprůměrné podíly:")
    print(df.filter(like="lc_").mean().round(3).to_string())


if __name__ == "__main__":
    main()
