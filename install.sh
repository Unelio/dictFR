#!/usr/bin/env bash
set -euo pipefail

source_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
app_dir=/usr/local/share/dictFR
command_path=/usr/local/bin/dictFR
desktop_path=/usr/local/share/applications/dictFR.desktop

if (( EUID != 0 )); then
    echo "Veuillez lancer ce script avec sudo : sudo \"./install.sh\"" >&2
    exit 1
fi

if [[ "$source_dir" == "$(realpath -m -- "$app_dir")" ]]; then
    echo "Lancez l'installation depuis le dossier source, pas depuis $app_dir." >&2
    exit 1
fi

if [[ ! -d "$source_dir/data" ]]; then
    echo "Dossier de données manquant : $source_dir/data" >&2
    exit 1
fi

if ! /usr/bin/python3 -c 'import gi; gi.require_version("Gtk", "3.0"); from gi.repository import Gtk' 2>/dev/null; then
    echo "Python 3, GTK 3 et PyGObject sont nécessaires." >&2
    echo "Sur Debian ou Ubuntu : sudo apt install python3 python3-gi gir1.2-gtk-3.0" >&2
    exit 1
fi

link_target="$(readlink -- "$command_path" || true)"
if [[ ( -e "$command_path" || -L "$command_path" ) &&
      "$link_target" != "$app_dir/dictFR" && "$link_target" != /opt/dictFR/dictFR ]]; then
    echo "Le chemin $command_path existe déjà et ne sera pas remplacé." >&2
    exit 1
fi

umask 022
install -d -m 0755 "$app_dir" "$app_dir/core" "$app_dir/data" "$(dirname -- "$command_path")" "$(dirname -- "$desktop_path")"
install -m 0755 "$source_dir/dictFR" "$app_dir/dictFR"
install -m 0644 "$source_dir/core/"*.py "$app_dir/core/"
install -m 0644 "$source_dir/"{dictFR.png,VERSION,CREDITS,LICENSE} "$app_dir/"
cp -R --no-preserve=ownership,mode -- "$source_dir/data/." "$app_dir/data/"
chmod -R u=rwX,go=rX "$app_dir/data"
ln -sfn -- "$app_dir/dictFR" "$command_path"
install -m 0644 "$source_dir/ressources/dictFR.desktop" "$desktop_path"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$(dirname -- "$desktop_path")" ||
        echo "Attention : impossible de mettre à jour la base des applications." >&2
fi

echo "Installation terminée. Lancez dictFR ou ouvrez Dictionnaire dans le menu des applications."
