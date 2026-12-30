# QuickDelete

Kleine Fedora-app om foto's uit te zoeken (JPEG/PNG met bijbehorende Canon CR2).

## Installeren

```bash
flatpak install --user https://danielmosss.github.io/QuickDelete/QuickDelete.flatpakref
```

Daarna staat **QuickDelete** gewoon tussen je apps. De eerste keer haalt Flatpak ook de
GNOME-runtime op van Flathub. Updates komen daarna binnen via `flatpak update` of je softwarewinkel.
Laat `--user` staan: het updatekanaal is niet ondertekend en werkt daarom niet voor het hele systeem.

Bij de [releases](https://github.com/danielmosss/QuickDelete/releases) staat ook een los bestand, zonder updates.
Weer verwijderen: `flatpak uninstall nl.danielmosss.FotosUitzoeken`.

## Werken

| Toets | Wat het doet |
|---|---|
| ← / → | Vorige / volgende foto |
| Delete | Markeert als verwijderd en gaat naar de volgende. Op een gemarkeerde foto: markering weg |
| Ctrl+Z | Haalt de markering van deze foto weg, of anders van de laatst gemarkeerde |
| F1 | Uitleg met een oefenrondje |

De startanimatie sla je over met een toets of klik. Staan animaties uit in Fedora, dan zie je hem niet.

Er verdwijnt niets tot je op **Uitgezocht** drukt en bevestigt. Dan gaan de gemarkeerde
foto's met hun CR2 naar de prullenbak. Tot die tijd staan je markeringen in
`.QuickDelete_Cache.json` in de fotomap, zodat je later verder kunt.

## Ontwikkelen

```bash
sudo dnf install python3-gobject gtk4
./start.sh                      # draaien zonder te installeren
/usr/bin/python3 -m unittest    # testen
```

GitHub Actions test elke push naar `main` en zet hem daarna als update klaar op GitHub Pages
(behalve als alleen de README of licentie wijzigt). Een nieuwe release uitbrengen: zet in
`flatpak/nl.danielmosss.FotosUitzoeken.metainfo.xml` een hoger `<release>` bovenaan en push naar `main`.

## Licentie

[MIT](LICENSE)
