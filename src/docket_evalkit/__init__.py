"""evalkit: kanıt üreten eval koşucusu.

Registry bir eval sonucunu saklar ve imzasını doğrular; onu **üretmez**. Bu paket
üretir: içerik adresli dataset, sürümü kilitli harness, vaka bazlı kayıt, imzalı
sonuç ve baseline'a karşı regresyon kapısı.
"""

from .dataset import Case, Dataset, DatasetError, canonical_hash, load_dataset
from .harness import CaseResult, Harness, HarnessError, RunRecord
from .regression import RegressionReport, compare, summary
from .result import ResultError, build_result, load_cases, write_cases
from .traces import TraceImport, cases_from_journal, load_journal, load_labels

__version__ = "0.1.1"

__all__ = [
    "Case",
    "CaseResult",
    "Dataset",
    "DatasetError",
    "Harness",
    "HarnessError",
    "RegressionReport",
    "ResultError",
    "RunRecord",
    "TraceImport",
    "build_result",
    "cases_from_journal",
    "canonical_hash",
    "compare",
    "load_cases",
    "load_journal",
    "load_labels",
    "load_dataset",
    "summary",
    "write_cases",
]
