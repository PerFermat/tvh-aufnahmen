#!/bin/bash
# Schnelle Prüfung vor dem Einspielen und auf GitHub (Action „check“): Syntax aller Python- und JavaScript-
# Dateien, Sprachdateien vollständig und gleich, Unit-Tests der reinen Funktionen.
set -euo pipefail
cd "$(dirname "$0")/.."
echo "Python-Syntax …"
python3 -m py_compile tvh-aufnahmen.py tvh_aufnahmen/*.py
echo "JavaScript-Syntax …"
for f in tvh_aufnahmen/static/*.js; do node --check "$f"; done
echo "Sprachdateien …"
python3 - <<'PY'
import json, glob, os
files = {os.path.basename(f): json.load(open(f)) for f in glob.glob('tvh_aufnahmen/lang/*.json')}
keys = {n: set(d) for n, d in files.items()}
ref = keys['de.json']
bad = {n: (sorted(ref - k)[:5], sorted(k - ref)[:5]) for n, k in keys.items() if k != ref}
assert not bad, 'Sprachdateien weichen ab (fehlt, zu viel): %s' % bad
empty = [(n, k) for n, d in files.items() for k, v in d.items() if not str(v).strip()]
assert not empty, 'leere Texte: %s' % empty[:5]
print('  %d Schlüssel je Sprache, %d Sprachen' % (len(ref), len(files)))
PY
echo "Unit-Tests …"
python3 -m unittest discover -s tests -q
echo "Alles in Ordnung."
