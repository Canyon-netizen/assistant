"""indexer — 论文索引管线（切块 + embedding + 入库）。

用法：
    python3 -m indexer.pipeline --scan workspace/papers
    python3 -m indexer.pipeline --file workspace/papers/x.pdf
    python3 -m indexer.pipeline --rebuild
"""

from .overview_evidence import overview_request, select_overview_evidence

from .simulation_parameters import simulation_matches

from .method_evidence import select_method_evidence

from .training_evidence import training_topics, training_cues, training_status

from .study_evidence import study_request, select_study_evidence

from .symbol_evidence import symbol_keys, select_symbol_evidence

from .pdf_table_layout import extract_table_layout, format_layout
