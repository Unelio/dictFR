# dictFR

Développé pour Linux avec une interface GTK3, dictFR est un logiciel complet en français qui intègre un lecteur de dictionnaires, un outil de conjugaison et un convertisseur de chiffres en lettres.

![Aperçu de l’application](app.png)

## Fonctionnalités

- 🔍 Recherche la définition d'un mot.
- 📚 Consultation de plusieurs dictionnaires.
- 🔤 Conjugaison des verbes français.
- 🔢 Écriture en lettres des nombres entiers positifs.
- ⭐ Importation et exportation des favoris.

## Releases

Téléchargez l'AppImage depuis la [page des versions](https://github.com/Unelio/dictFR/releases).

## Installation

Prérequis (Debian / Ubuntu / Mint):

- Linux avec un environnement graphique.
- Python 3.8 ou plus récent, GTK 3 et les liaisons Python PyGObject.

```sh
sudo apt install python3 python3-gi gir1.2-gtk-3.0
```

Ensuite, depuis le dossier du projet, exécutez le script install.sh avec les droits administrateur :

```sh
sudo ./install.sh
```

## Licences et crédits

Le code de dictFR est distribué sous [licence MIT](LICENSE). Les dictionnaires et les données de conjugaison sont soumis à leurs propres conditions : les informations sur leurs licences sont disponibles dans [CREDITS](CREDITS) et dans le menu **Aide → Crédits**.
