"""巨潮旧版 HTML / JS 公告文本提取单测（无网络）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # -> manu/etf_rotation
from v8.data.fetch_st_announcements import _html_to_text, _is_index_like, _js_to_text  # noqa: E402


def test_index_like_filter_matches_run_universe():
    assert _is_index_like("SH000300") is True
    assert _is_index_like("SZ399300") is True
    assert _is_index_like("SH600000") is False
    assert _is_index_like("BJ430017") is False


def test_html_to_text_decodes_gb18030_and_skips_script():
    raw = (
        "<html><head><script>var noisy='忽略我'</script><meta charset='gb2312'></head>"
        "<body><p>证券简称由“ST甲”变更为“甲股份”</p><p>自2020年6月1日起</p></body></html>"
    ).encode("gb18030")
    text = _html_to_text(raw)
    assert "证券简称由“ST甲”变更为“甲股份”" in text
    assert "自2020年6月1日起" in text
    assert "忽略我" not in text


def test_js_to_text_extracts_affiches_payload():
    raw = (
        'var affiches=[{"Title":"公司名称及证券简称变更","Time":"2014-06-24",'
        '"Zw":"自2014年6月24日起，公司证券简称由“中科健”变更为“中科江南”。<br>"}]'
    ).encode("gb18030")
    text = _js_to_text(raw)
    assert "公司名称及证券简称变更" in text
    assert "证券简称由“中科健”变更为“中科江南”" in text
