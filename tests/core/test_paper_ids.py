"""编号必须整串匹配；格式识别不触网。"""
import pytest

from core.paper_ids import parse_arxiv_id


@pytest.mark.parametrize("text,base,version", [
    ("2610.26994", "2610.26994", None),
    (" 2610.26994v2 \n", "2610.26994", 2),
    ("ARXIV: 2610.26994v12", "2610.26994", 12),
    ("arXiv:cs/0501001v2", "cs/0501001", 2),
    ("cs/0501001", "cs/0501001", None),
    ("math.GT/0309136v1", "math.GT/0309136", 1),
    ("https://arxiv.org/abs/2610.26994v2", "2610.26994", 2),
    ("https://arxiv.org/pdf/2610.26994v2.pdf", "2610.26994", 2),
    ("http://arxiv.org/pdf/cs/0501001.pdf", "cs/0501001", None),
    ("https://arxiv.org/abs/cs/0501001v2", "cs/0501001", 2),
    ("0704.0001", "0704.0001", None),
])
def test_supported_forms(text, base, version):
    assert parse_arxiv_id(text) == {"base": base, "version": version,
                                    "normalized": base + (f"v{version}" if version else "")}


@pytest.mark.parametrize("text", [None, 123, "", " \n", "A paper about 2610.26994",
                                   "2610.26994 2610.26995", "2610.26994,2610.26995",
                                   "arXiv:2610.26994/arXiv:2610.26995",
                                   "https://example.com/abs/2610.26994", "2610.26994v0",
                                   "2610.26994v2 extra", "cs/050100", "2610.269940",
                                   "https://arxiv.org/abs/2610.26994?other=2610.26995"])
def test_non_ids_are_titles(text):
    assert parse_arxiv_id(text) is None
