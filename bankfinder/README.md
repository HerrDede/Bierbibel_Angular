# Sitzbank Finder für macOS

Eine kleine Desktop-App, die Sitzbänke (`amenity=bench`) aus OpenStreetMap auf
einer Karte anzeigt. Die Anwendung verwendet Tkinter und Pillow zur Darstellung der
Kartenkacheln.

## Starten

Voraussetzung ist Python 3.9 oder neuer mit Tkinter. Im Terminal:

```bash
cd bankfinder
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
python3 bankfinder.py
```

Die Startansicht ist Berlin-Mitte. Da die App keinen Standort automatisch ermittelt,
kannst du einen Ort oder eine Adresse suchen, Koordinaten als `Breitengrad, Längengrad`
eingeben oder auf die Karte klicken. Nach einem Ziehen der Karte lädt **Diesen Bereich
durchsuchen** die Sitzbänke am neuen Kartenmittelpunkt. Der Umkreis lässt sich zwischen
250 m und 5 km einstellen. Ein ausgewählter Eintrag kann in Apple Karten geöffnet werden.

## Daten und Datenschutz

Für Kartenkacheln werden die OpenStreetMap-Kachelserver, für die Ortssuche Nominatim und
für Sitzbänke die Overpass API abgefragt. Es wird kein Standort im Hintergrund ermittelt
oder gespeichert. Die eingegebene Adresse wird für die Suche an Nominatim gesendet; der
gewählte Kartenmittelpunkt und Umkreis werden für die Sitzbanksuche an Overpass gesendet.
Eine Internetverbindung ist erforderlich. Die Kartenansicht enthält die erforderliche
Namensnennung **© OpenStreetMap-Mitwirkende**.

Die Daten stammen aus OpenStreetMap und können unvollständig oder veraltet sein. Die
Anwendung ist ein unabhängiges Projekt und wird nicht von OpenStreetMap betrieben.
