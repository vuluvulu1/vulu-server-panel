"""Çeviri denetimi: arayüzdeki her Türkçe metnin İngilizcesi var mı, yer tutucuları aynı mı?"""
import ast
import json
import re

from conftest import ROOT

EN = json.loads((ROOT / "app/i18n/en.json").read_text(encoding="utf-8"))
_LIT = r"""(?:'((?:\\.|[^'\\])*)'|"((?:\\.|[^"\\])*)"|`((?:\\.|[^`\\])*)`)"""


def _unescape(s: str) -> str:
    return re.sub(r"\\(u[0-9a-fA-F]{4}|.)", lambda m: chr(int(m[1][1:], 16)) if len(m[1]) == 5 else {"n": "\n", "t": "\t"}.get(m[1], m[1]), s)


def texts() -> dict[str, str]:
    out = {}
    for f in (ROOT / "app").rglob("*.py"):
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in ("_t", "_") and n.args \
                    and isinstance(n.args[0], ast.Constant) and isinstance(n.args[0].value, str):
                out[n.args[0].value] = f.name
    for f in [*(ROOT / "app/static/js").glob("*.js"), *(ROOT / "app/templates").rglob("*.html")]:
        if f.name == "i18n.js":
            continue
        text = f.read_text(encoding="utf-8")
        for m in re.finditer(r"(?<![\w$])(?:_t|_)\(\s*" + _LIT, text):
            out[_unescape(next(g for g in m.groups() if g is not None))] = f.name
        for m in re.finditer(r'\{(?:%|\{)-?\s*(?:call )?(?:page_header|empty_state|stat_tile|wizard_back)\((.*)\)\s*-?(?:%|\})\}', text):
            for s in re.findall(r'"((?:\\.|[^"\\])*)"', re.sub(r'_\("[^"]*"\)', "", m[1])):   # makrolar başlığı kendisi çevirir
                if re.search(r"[a-zçğıöşü] [a-zçğıöşü]", s):
                    out[_unescape(s)] = f.name
    return out


def test_every_text_is_translated():
    missing = {k: f for k, f in texts().items() if k not in EN}
    assert not missing


def test_placeholders_match():
    def marks(s):
        return sorted(re.findall(r"\{\w+\}", s))
    assert not [k for k, v in EN.items() if marks(k) != marks(v)]
