"""The CLI must make the live-clock blocker explicit without attaching MT5."""

from axiom_forex.cli import main


def test_check_clock_explains_missing_independent_utc_evidence(capsys):
    assert main(["check-clock"]) == 2
    output = capsys.readouterr().out
    assert "BLOCKED" in output
    assert "no independent UTC cross-check" in output
    assert "execution remains disabled" in output
