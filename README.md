# fotos_uitzoeken

Kleine Fedora-app om foto's uit te zoeken (JPEG/PNG met bijbehorende Canon CR2).

## Starten

```bash
sudo dnf install python3-gobject gtk4   # staat op Fedora Workstation meestal al klaar
./start.sh
```

Liever starten vanuit je apps-overzicht? Draai één keer `./installeer.sh`.

## Werken

| Toets | Wat het doet |
|---|---|
| ← / → | Vorige / volgende foto |
| Delete | Markeert als verwijderd en gaat naar de volgende. Op een gemarkeerde foto: markering weg |
| Ctrl+Z | Haalt de markering van deze foto weg, of anders van de laatst gemarkeerde |

Er verdwijnt niets tot je op **Uitgezocht** drukt en bevestigt. Dan gaan de gemarkeerde
foto's met hun CR2 naar de prullenbak. Tot die tijd staan je markeringen in
`.foto-uitzoeken.json` in de fotomap, zodat je later verder kunt.

## Testen

```bash
/usr/bin/python3 -m unittest
```
