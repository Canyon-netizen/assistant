"""仓库来源凭据不应被参数头复制进可下载报告；原参数仍供执行。"""
from workflows.engine import _save_step_output


def test_repository_url_credentials_do_not_enter_artifact_header(tmp_path):
    url="https://alice:private-password@example.org/r.git?access_token=private-token#private-fragment"
    params={"repo_url":url,"ref":"v1","workdir":"local"}
    path,error=_save_step_output("repro_bench","metrics_check","实际核对内容",params,tmp_path)
    assert not error
    from pathlib import Path
    text=Path(path).read_text()
    assert "https://example.org/r.git" in text and "private" not in text
    assert "实际核对内容" in text and params["repo_url"]==url
