# Vektorizator — JPG/PNG v SVG

Lokalna aplikacija za paketno vektoriziranje. Barvne slike obdela VTracer, črno-bele pa potrace.

## Namestitev (Linux)

```bash
bash namesti.sh
```

Ročno: `sudo apt install python3-tk potrace librsvg2-bin` in `pip install vtracer pillow`.

## Grafični vmesnik

```bash
.venv/bin/python vektorizator.py            # prazno okno
.venv/bin/python vektorizator.py mapa/      # takoj doda slike iz mape
```

1. **Dodaj slike / Dodaj mapo** (po želji tudi s podmapami).
2. Izberi **prednastavitev**, nato po potrebi popravi nastavitve. Predogled izbrane slike se sproti posodablja.
3. Izberi **izhod**: podmapa `svg/` poleg izvirnika ali svoja mapa, pri čemer se struktura podmap ohrani.
4. **Pretvori vse** ali **Pretvori izbrane**. Obdelava teče vzporedno v več procesih.

Nastavitve se shranijo v `~/.config/vektorizator/nastavitve.json`.

## Ukazna vrstica

```bash
python3 vektorizator.py --cli slike/ -r -o izhod/ -p "Logotip (malo barv)" --brez-ozadja
python3 vektorizator.py --cli skeni/ -o izhod/ -p "Črno-belo / sken" --prag 140
python3 vektorizator.py --cli logo.jpg -o izhod/ --paleta "#000000,#e30613" --mm 300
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
