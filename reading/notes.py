"""将速览和精读追加到 A 的笔记表，同次运行去重。"""
from mcp_server.state import add_note


def write(state_conn, papers_conn, paper_id, kind, content, *, model,
          prompt_version, run_id, source=None, input: dict | None = None) -> int | None:
    if kind not in ("four-part", "deep-dive"):
        raise ValueError("笔记 kind 只能是 four-part 或 deep-dive")
    if papers_conn.execute("SELECT 1 FROM papers WHERE id=?", (paper_id,)).fetchone() is None:
        raise ValueError(f"论文不存在：{paper_id}")
    if not isinstance(content, str):
        raise ValueError("笔记 content 必须是已序列化的字符串")
    existing = state_conn.execute(
        "SELECT 1 FROM paper_notes WHERE paper_id=? AND kind=? "
        "AND json_extract(provenance_json, '$.run_id')=? LIMIT 1",
        (paper_id, kind, run_id)).fetchone()
    if existing is not None:
        return None
    provenance = {"author": model, "paper_id": paper_id, "run_id": run_id,
                  "version": f"{kind}@{prompt_version}",
                  "note": f"prompt={kind}@{prompt_version}" + (f"; source={source}" if source else "")}
    if input is not None:
        provenance["note"] += (f"; input_chars={input['input_chars']}; input_used={input['input_used']}"
                               f"; chunks={input['chunks']}; merged={int(input['merged'])}"
                               f"; truncated={int(input['truncated'])}")
    return add_note(state_conn, paper_id, kind, content, provenance=provenance)
