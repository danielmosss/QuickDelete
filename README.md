# Fotozeef

Kleine Fedora-app om foto's uit te zoeken (JPEG/PNG met bijbehorende Canon CR2).

## Installeren

Download [`fotos-uitzoeken.flatpak`](fotos-uitzoeken.flatpak) en draai één keer:

```bash
flatpak install --user ~/Downloads/fotos-uitzoeken.flatpak
```

Nieuwe versie over een oude heen zetten: zelfde commando met `--reinstall` erbij.

Daarna staat **Fotozeef** gewoon tussen je apps. De eerste keer haalt Flatpak ook de
GNOME-runtime op van Flathub. Weer verwijderen: `flatpak uninstall --user nl.danielmosss.FotosUitzoeken`.

## Werken

| Toets | Wat het doet |
|---|---|
| ← / → | Vorige / volgende foto |
| Delete | Markeert als verwijderd en gaat naar de volgende. Op een gemarkeerde foto: markering weg |
| Ctrl+Z | Haalt de markering van deze foto weg, of anders van de laatst gemarkeerde |

De startanimatie sla je over met een toets of klik. Staan animaties uit in Fedora, dan zie je hem niet.

Er verdwijnt niets tot je op **Uitgezocht** drukt en bevestigt. Dan gaan de gemarkeerde
foto's met hun CR2 naar de prullenbak. Tot die tijd staan je markeringen in
`.foto-uitzoeken.json` in de fotomap, zodat je later verder kunt.

## Ontwikkelen

```bash
sudo dnf install python3-gobject gtk4 flatpak-builder
./start.sh                      # draaien zonder te installeren
/usr/bin/python3 -m unittest    # testen
```

Na een wijziging een nieuwe `fotos-uitzoeken.flatpak` maken:

```bash
flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
flatpak-builder --user --install-deps-from=flathub --force-clean --repo=repo build flatpak/nl.danielmosss.FotosUitzoeken.yml
flatpak build-bundle repo fotos-uitzoeken.flatpak nl.danielmosss.FotosUitzoeken --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo
```
