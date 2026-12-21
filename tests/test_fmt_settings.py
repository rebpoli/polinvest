from pathlib import Path

from polinvest import fmt
from polinvest.settings import Settings


def test_num_ptbr() -> None:
    assert fmt.num(1234567.891, 2) == "1.234.567,89"
    assert fmt.num(5.68361, 4) == "5,6836"
    assert fmt.num(166636, 0) == "166.636"


def test_change_price_vs_rate() -> None:
    assert fmt.change(0.95, 1570.0) == "+0,95%"
    assert fmt.change(-2.7, -1200.0) == "-2,70%"
    assert fmt.change(0.6, 0.03, is_rate=True) == "+0,03 p.p."
    assert fmt.change(None, None) == ""


def test_settings_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    s = Settings(currency="USD", real_terms=True, enable_yahoo=True)
    s.save(path)
    assert Settings.load(path) == s


def test_settings_ignores_unknown_and_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.write_text('{"currency": "USD", "campo_antigo": 1}')
    assert Settings.load(path).currency == "USD"
    path.write_text("{ isto não é json")
    assert Settings.load(path) == Settings()
