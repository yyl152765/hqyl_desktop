"""Real deep-path filesystem tests using synthetic monthly documents only."""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from backend.services import shopee_id_income_report as income
from backend.services.shopee_id_invoice_gateway import download_pdf
from backend.services.shopee_invoice_site import use_site
from backend.services.shopee_monthly_paths import io_path, download_workspace
from tests.shopee_id_fixtures import income_file
from tests.test_shopee_id_invoice_gateway import valid_pdf_bytes
from tests.test_shopee_vn_invoice import vn_workbook


def deep_root(tmp_path):
    root = tmp_path / ("a" * 80) / ("b" * 80) / ("c" * 80) / ("d" * 40)
    assert len(str(root)) > 300
    return root


def browser_writing(folder, filename, payload):
    browser = Mock()
    driver = Mock()
    browser._driver.return_value = driver
    download = {}
    def configure(_command, options):
        if options["behavior"] == "allow":
            path = Path(options["downloadPath"])
            assert not str(path).startswith(chr(92) * 2 + "?" + chr(92)), "Chromium rejects extended paths"
            assert os.name != "nt" or len(str(path)) <= 160
            download["path"] = path
            browser.download_location = path
    driver.execute_cdp_cmd.side_effect = configure
    browser.click.side_effect = lambda *_: (download["path"] / filename).write_bytes(payload)
    return browser


def bundle_bytes(tmp_path):
    paths = [vn_workbook(tmp_path), vn_workbook(tmp_path, "shopee_xi")]
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for path in paths:
            archive.writestr(path.name, path.read_bytes())
    return paths[0].with_suffix(".zip").name, stream.getvalue()


@pytest.mark.skipif(os.name != "nt", reason="Windows namespace conversion")
def test_windows_io_path_handles_local_unc_and_is_idempotent(tmp_path):
    converted = io_path(tmp_path / "document.xlsx")
    assert str(converted).startswith("\\\\?\\")
    assert io_path(converted) == converted
    assert str(io_path(r"\\server\share\folder\document.xlsx")) == r"\\?\UNC\server\share\folder\document.xlsx"
    assert io_path("relative.xlsx").name == "relative.xlsx"


@pytest.mark.skipif(os.name == "nt", reason="POSIX pass-through")
def test_posix_io_path_preserves_relative_paths():
    assert io_path("relative/document.xlsx") == Path("relative/document.xlsx")


def test_vn_zip_download_and_bundle_validation_support_deep_paths(tmp_path):
    filename, payload = bundle_bytes(tmp_path / "source")
    root = deep_root(tmp_path)
    folder = root / "invoices" / "synthetic" / "Income_Report"
    browser = browser_writing(folder, filename, payload)
    with use_site("VN"):
        result = income.download_income_xlsx(browser, "synthetic", "#download", folder,
                                            target_month="2026-10", timeout=2, poll_interval=.01)
    assert {part["component"] for part in result["income_components"]} == {"main", "shopee_xi"}
    checked = income.validate_income_bundle(result, "2026-10", "VN", root)
    assert len(checked["income_components"]) == 2
    for record in [result, result["source_archive"], *result["income_components"]]:
        assert not record["path"].startswith("\\\\?\\")
        assert io_path(record["path"]).is_file()
    browser.click.assert_called_once()
    actual_download = Path(browser._driver.return_value.execute_cdp_cmd.call_args_list[0].args[1]["downloadPath"])
    if os.name == "nt" and len(str(folder)) > 160:
        assert actual_download != folder
        assert not actual_download.exists()
    else:
        assert actual_download == folder


def test_id_xlsx_and_pdf_download_support_deep_paths(tmp_path):
    root = deep_root(tmp_path)
    original = Path(income_file(tmp_path / "source")["path"])
    folder = root / "income"
    browser = browser_writing(folder, original.name, original.read_bytes())
    with use_site("ID"):
        result = income.download_income_xlsx(browser, "synthetic", "#download", folder,
                                            target_month="2026-10", timeout=2, poll_interval=.01)
        pdf_folder = root / "pdf"
        pdf_browser = browser_writing(pdf_folder, "synthetic.pdf", valid_pdf_bytes())
        pdf = download_pdf(pdf_browser, "synthetic", "#master", pdf_folder, timeout=2, poll_interval=.01)
    assert result["currency"] == "Rp"
    assert Path(result["path"]).parent == folder
    assert Path(pdf["path"]).parent == pdf_folder
    assert not pdf["path"].startswith("\\\\?\\")
    browser.click.assert_called_once()
    actual_download = Path(browser._driver.return_value.execute_cdp_cmd.call_args_list[0].args[1]["downloadPath"])
    if os.name == "nt" and len(str(folder)) > 160:
        assert actual_download != folder
        assert not actual_download.exists()
    else:
        assert actual_download == folder
    pdf_browser.click.assert_called_once()


def test_archive_disk_error_is_reported_once_instead_of_waiting_for_download(tmp_path, monkeypatch):
    filename, payload = bundle_bytes(tmp_path / "source")
    folder = tmp_path / "download"
    browser = browser_writing(folder, filename, payload)
    original_write = Path.write_bytes
    failures = []
    def denied_temporary(path, data):
        if path.suffix == ".tmp":
            failures.append(path)
            raise PermissionError(13, "synthetic denial")
        return original_write(path, data)
    monkeypatch.setattr(Path, "write_bytes", denied_temporary)
    with use_site("VN"), pytest.raises(ValueError, match="ZIP 已下载.*解包"):
        income.download_income_xlsx(browser, "synthetic", "#download", folder,
                                    target_month="2026-10", timeout=.2, poll_interval=.01)
    assert len(failures) == 1
    assert (folder / filename).read_bytes() == payload
    browser.click.assert_called_once()
    actual_download = Path(browser._driver.return_value.execute_cdp_cmd.call_args_list[0].args[1]["downloadPath"])
    if os.name == "nt" and len(str(folder)) > 160:
        assert actual_download != folder
        assert not actual_download.exists()
    else:
        assert actual_download == folder



@pytest.mark.skipif(os.name != "nt", reason="Windows short download staging")
def test_staging_keeps_original_after_validation_failure(tmp_path):
    folder = deep_root(tmp_path) / "invalid"
    browser = browser_writing(folder, "invalid.pdf", b"not a PDF")
    with pytest.raises(ValueError, match="下载暂存保留于") as error:
        download_pdf(browser, "synthetic", "#download", folder, timeout=.1, poll_interval=.01)
    stage = browser.download_location
    assert str(stage) in str(error.value)
    assert (stage / "invalid.pdf").read_bytes() == b"not a PDF"
    assert not any(io_path(folder).iterdir())
    browser.click.assert_called_once()
    # Remove only this test-owned fixture after verifying production retained it.
    (stage / "invalid.pdf").unlink()
    stage.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows short download staging")
@pytest.mark.parametrize("failure", ["copy", "destination_changed", "extra_file"])
def test_staging_retains_source_when_archive_or_cleanup_is_unverified(tmp_path, failure, monkeypatch):
    folder = deep_root(tmp_path) / failure
    with pytest.raises(ValueError, match="下载暂存保留于") as error:
        with download_workspace(folder) as workspace:
            stage = workspace.download_path
            source = stage / "synthetic.pdf"
            source.write_bytes(valid_pdf_bytes())
            if failure == "copy":
                original_open = Path.open
                def denied(path, mode="r", *args, **kwargs):
                    if mode == "xb":
                        raise PermissionError(13, "synthetic denied copy")
                    return original_open(path, mode, *args, **kwargs)
                with monkeypatch.context() as patched:
                    patched.setattr(Path, "open", denied)
                    workspace.archive_file(source)
            else:
                destination = workspace.archive_file(source)
                if failure == "destination_changed":
                    io_path(destination).write_bytes(b"modified")
                else:
                    (stage / "unarchived.pdf").write_bytes(valid_pdf_bytes("extra"))
    assert str(stage) in str(error.value)
    assert source.read_bytes() == valid_pdf_bytes()
    for child in stage.iterdir():
        child.unlink()
    stage.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows short download staging")
def test_staging_error_preserves_browser_authentication_classification(tmp_path):
    from backend.core.ziniao_browser import ZiniaoBrowserError
    with pytest.raises(ZiniaoBrowserError) as error:
        with download_workspace(deep_root(tmp_path)) as workspace:
            stage = workspace.download_path
            raise ZiniaoBrowserError("synthetic session lost", auth=True)
    assert error.value.auth is True
    assert str(stage) in str(error.value)
    assert stage.is_dir()
    stage.rmdir()



@pytest.mark.skipif(os.name != "nt", reason="Windows short download staging")
@pytest.mark.parametrize("exception", [PermissionError, FileNotFoundError])
def test_zip_archive_write_error_fails_after_one_click(tmp_path, monkeypatch, exception):
    filename, payload = bundle_bytes(tmp_path / "source")
    folder = deep_root(tmp_path) / "zip"
    browser = browser_writing(folder, filename, payload)
    original_open = Path.open
    attempts = []
    def denied(path, mode="r", *args, **kwargs):
        if mode == "xb":
            attempts.append(path)
            raise exception(13, "synthetic archive failure")
        return original_open(path, mode, *args, **kwargs)
    monkeypatch.setattr(Path, "open", denied)
    with use_site("VN"), pytest.raises(ValueError, match="归档失败.*下载暂存保留于"):
        income.download_income_xlsx(browser, "synthetic", "#download", folder,
                                    target_month="2026-10", timeout=2, poll_interval=.01)
    assert len(attempts) == 1
    browser.click.assert_called_once()
    stage = browser.download_location
    assert (stage / filename).read_bytes() == payload
    (stage / filename).unlink()
    stage.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Windows short download staging")
def test_stage_cleanup_rejects_replaced_directory_identity(tmp_path):
    folder = deep_root(tmp_path)
    with pytest.raises(ValueError, match="身份已变化"):
        with download_workspace(folder) as workspace:
            stage = workspace.download_path
            source = stage / "synthetic.pdf"
            source.write_bytes(valid_pdf_bytes())
            workspace.archive_file(source)
            retained = stage.with_name(stage.name + "-retained")
            stage.rename(retained)
            stage.mkdir()
            (stage / source.name).write_bytes(valid_pdf_bytes())
    assert (retained / source.name).read_bytes() == valid_pdf_bytes()
    assert (stage / source.name).read_bytes() == valid_pdf_bytes()
    for owned in (stage, retained):
        (owned / source.name).unlink()
        owned.rmdir()
