"""The CLI must make no compatibility claim without attaching to a terminal."""

from axiom_forex.cli import main


def test_check_clock_is_read_only_and_does_not_claim_broker_compatibility(capsys):
    assert main(["check-clock"]) == 2
    output = capsys.readouterr().out
    assert "NOT CHECKED" in output
    assert "copy_ticks_from" in output
    assert "exact broker deal IDs" in output
    assert "Tradeify compatibility is unverified" in output
