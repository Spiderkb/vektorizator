# Vektorizator — JPG/PNG v SVG

Lokalna aplikacija za paketno vektoriziranje. Barvne slike obdela VTracer, črno-bele pa potrace.

## Namestitev (Linux)

```bash
bash namesti.sh
```

Ročno: `sudo apt install python3-tk potrace librsvg2-bin` in `pip install vtracer pillow tkinterdnd2 numpy scipy`.

Če je bilo okolje že nameščeno: `.venv/bin/pip install --ignore-installed pillow tkinterdnd2 numpy scipy`

## Grafični vmesnik

```bash
.venv/bin/python vektorizator.py            # prazno okno
.venv/bin/python vektorizator.py mapa/      # takoj doda slike iz mape
```

1. **Povleci slike ali mape** v okno ali uporabi **Dodaj slike / Dodaj mapo** (po želji tudi s podmapami).
2. Privzeta prednastavitev je **Samodejno (za vsako sliko)**: aplikacija prepozna vrsto slike in za vsako datoteko posebej izbere nastavitve. Prepoznana vrsta je v stolpcu *Prepoznano*, izbrane vrednosti pa so ob izboru slike vidne v nastavitvah. Ko katerokoli nastavitev spremeniš, se prednastavitev preklopi na *Po meri* in velja za vse slike.
3. Izberi **izhod**: podmapa `svg/` poleg izvirnika ali svoja mapa, pri čemer se struktura podmap ohrani.
4. **Pretvori vse** ali **Pretvori izbrane**. Obdelava teče vzporedno v več procesih.

Nastavitve se shranijo v `~/.config/vektorizator/nastavitve.json`.

## Samodejna prepoznava

| Vrsta | Kako jo prepozna | Kaj nastavi |
|---|---|---|
| ČB znak / sken | sivine, dve jasni skupini svetlosti | potrace, prag po Otsuju, obrne pri svetlem na temnem, brez ozadja |
| ČB črtna risba | kot zgoraj, črnila pod 6 % | ostrejši vogali, brez glajenja šuma |
| Logotip | do 8 izrazitih barv, brez prelivov | število barv = izrazite barve, odstrani enotno ozadje |
| Ilustracija | več ploskovnih barv | 8–40 barv |
| Fotografija | veliko barv in prelivov | 32 barv, obdelava do 1600 px |

Za JPG vklopi odstranjevanje šuma, majhne slike pa pred sledenjem poveča. Enote, krivulje in izhod ostanejo, kot jih nastaviš.

## Obrni ploskve

Razdelek **Obrni ploskve** v nastavitvah:

- **Notranje luknje / maske**: prosojne ali bele luknje znotraj ploskve postanejo polne ploskve, ploskev pa postane prosojna. Primer: črn pravokotnik s prosojnim krogom → v SVG ostane samo črn krog.
- **Celotna slika (negativ)**: obrne vse, tudi prostor okoli ploskve.
- **Barva obrnjenih ploskev**: prazno pomeni barvo okoliške ploskve.

Pri slikah z belo podlago (JPG) vklopi tudi **Odstrani ozadje**, sicer slika nima lukenj. Velja tudi v samodejnem načinu.

## Ukazna vrstica

```bash
python3 vektorizator.py --cli slike/ -r -o izhod/                 # samodejno za vsako sliko
python3 vektorizator.py --cli slike/ -r -o izhod/ -p "Logotip (malo barv)" --brez-ozadja
python3 vektorizator.py --cli skeni/ -o izhod/ -p "Črno-belo / sken" --prag 140
python3 vektorizator.py --cli logo.jpg -o izhod/ --paleta "#000000,#e30613" --mm 300
python3 vektorizator.py --cli maske/ -o izhod/ --obrni-ploskve luknje   # luknje → ploskve
python3 vektorizator.py --cli --help
```

## Nasveti

| Želiš | Nastavi |
|---|---|
| Točne spot barve | **Fiksna paleta**: vse se preslika na naštete barve, brez sivih robov |
| Čiste robove logotipa | Manj barv (3–6) in **Odstrani šum JPEG = 3** |
| Gladke krivulje iz majhne slike | **Povečaj majhne do** 2000–3000 px |
| Brez belega ozadja | **Odstrani ozadje** (barva roba postane prosojna) |
| Ostre vogale pri ČB | Prednastavitev *Tehnična risba* ali **Gladkost** pod 0.5 |
| SVG v pravi tiskarski velikosti | Enota **mm pri DPI** (npr. 300) |
