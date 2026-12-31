"""
Pydantic result payload schemas.

One schema per result table; each mirrors the corresponding JACKPOT
database table exactly. Schemas are imported by:

- parsers in ``jackpot-nf/pipelines/*/parsers/*.py`` (Sessions J-M)
- the ``jackpot-backend`` registration endpoint (Session I)

The ``RESULT_SCHEMAS`` dict at the bottom maps a ``result_type`` path
segment to its Pydantic class. The registration endpoint looks up the
class from this dict to validate incoming payloads.
"""

from .amr import AMRResult
from .assembly_qc import AssemblyQC
from .detection_inputs import DetectionInputs
from .mag_qc import MAGQC
from .nextclade import NextcladeResult
from .pangolin import PangolinResult
from .screening_results import ScreeningResult
from .taxonomic_profile import TaxonomicProfile
from .tb_typing import TBTypingResult
from .typing_result import TypingResult
from .wastewater import WastewaterLineageAbundance

RESULT_SCHEMAS: dict[str, type] = {
    "amr_results": AMRResult,
    "typing_results": TypingResult,
    "pangolin_results": PangolinResult,
    "nextclade_results": NextcladeResult,
    "tb_typing_results": TBTypingResult,
    "assembly_qc": AssemblyQC,
    "mag_qc": MAGQC,
    "taxonomic_profile": TaxonomicProfile,
    "detection_inputs": DetectionInputs,
    "wastewater_lineage_abundance": WastewaterLineageAbundance,
    "screening_results": ScreeningResult,
}

__all__ = [
    "RESULT_SCHEMAS",
    "AMRResult",
    "AssemblyQC",
    "DetectionInputs",
    "MAGQC",
    "NextcladeResult",
    "PangolinResult",
    "ScreeningResult",
    "TaxonomicProfile",
    "TBTypingResult",
    "TypingResult",
    "WastewaterLineageAbundance",
]
