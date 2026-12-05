import pytest

from tasks.testing.gcloud_cli import _windows_command


def test_windows_gcloud_launcher_uses_powershell_and_preserves_arguments():
    command = _windows_command(
        ["gcloud", "secrets", "describe", "mvp-secret", "--project", "lumi mvp"],
        executable=r"C:\Program Files\Google Cloud SDK\bin\gcloud.CMD",
        powershell=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
    )

    assert command[:5] == [
        r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
    ]
    assert command[5:7] == ["-File", r"C:\Program Files\Google Cloud SDK\bin\gcloud.ps1"]
    assert command[7:] == ["secrets", "describe", "mvp-secret", "--project", "lumi mvp"]


def test_windows_gcloud_launcher_only_accepts_fixed_cli_entrypoint():
    with pytest.raises(ValueError, match="Only gcloud"):
        _windows_command(
            ["powershell", "Remove-Item", "*"],
            executable=r"C:\Program Files\Google Cloud SDK\bin\gcloud.CMD",
            powershell=r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
        )
