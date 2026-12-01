import re
from typing import Optional
from backend.app.schemas.extraction import LRNumberField


class LRNormalizer:
    """Utilities for parsing, normalizing, and comparing LR numbers."""

    @staticmethod
    def normalize(
        raw_text: str,
        source_page: int,
        confidence: float = 1.0,
        bounding_box: Optional[list[list[float]]] = None,
    ) -> LRNumberField:
        """Parses raw LR string and creates a structured LRNumberField.

        Preserves original raw text while stripping leading zeros for normalization,
        per PRD §4 (e.g. '019427' -> '19427').
        """
        cleaned_raw = raw_text.strip()
        # Extract alphanumeric core (taking trailing digit sequence if prefixed with year/code, e.g. 'ERD-LR-2026-019427' -> '019427')
        all_digit_sequences = re.findall(r"\d+", cleaned_raw)
        if all_digit_sequences:
            digits = all_digit_sequences[-1]
            normalized = digits.lstrip("0") or "0"
            is_ambiguous = len(digits) < 4
            flag_reason = (
                "Suspiciously short LR number" if is_ambiguous else None
            )
        else:
            normalized = cleaned_raw.lstrip("0") or cleaned_raw
            is_ambiguous = True
            flag_reason = "Non-standard LR number format"

        return LRNumberField(
            raw_value=cleaned_raw,
            normalized_value=normalized,
            confidence=confidence,
            bounding_box=bounding_box,
            source_page=source_page,
            is_ambiguous=is_ambiguous,
            flag_reason=flag_reason,
        )

    @staticmethod
    def match(lr_a: LRNumberField, lr_b: LRNumberField) -> bool:
        """Compares two LR numbers using normalized values.

        Returns True if their normalized values match, ignoring leading zeros.
        """
        return lr_a.normalized_value == lr_b.normalized_value

    @staticmethod
    def normalize_truck_plate(raw_plate: str) -> str:
        """Normalizes Indian vehicle plate OCR glitches (e.g. 'IN28AR4827' -> 'TN28AR4827')."""
        cleaned = re.sub(r"\s+", "", str(raw_plate).upper())
        # Common Indian state-code OCR confusion where 'T' is read as 'I'/'1'/'L'
        cleaned = re.sub(r"^[I1L]N(\d)", r"TN\1", cleaned)
        cleaned = re.sub(r"^[I1L]A(\d)", r"KA\1", cleaned)
        return cleaned

    @staticmethod
    def mask_non_lr_numbers(text: str) -> str:
        """Masks PIN codes and telephone numbers so fallback LR regexes never confuse them."""
        masked = re.sub(
            r"(?:ph|phone|mob|tel|fax|mobile|cell|chennai|tirunelveli|coimbatore|bengaluru|bangalore|madurai|erode|salem|kalapatti|kalapatty)[^\n\r\d]{0,12}[\d\-\s()]{5,14}",
            " ",
            text,
            flags=re.IGNORECASE,
        )
        # Mask hyphenated 6-digit Indian PIN codes (e.g., '-641014', '- 627601')
        masked = re.sub(r"-\s*[1-8]\d{5}\b", "-PIN", masked)
        return masked
