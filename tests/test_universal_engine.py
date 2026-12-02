import math
from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.services.extraction.common_utils import (
    extract_consignor_and_from,
    repair_lr_by_series,
    split_glued_words,
)
from backend.app.services.extraction.erode.despatch_extractor import ErodeDespatchExtractor
from backend.app.services.extraction.tirunelveli.invoice_extractor import MaterialInvoiceExtractor

client = TestClient(app)


def _box(x: float, y: float, w: float = 80.0, h: float = 14.0) -> list[list[float]]:
    return [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]


def _tilt_box(x: float, y: float, angle_deg: float = 4.0, cx: float = 500.0, cy: float = 500.0) -> list[list[float]]:
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    dx, dy = x - cx, y - cy
    rx = cx + dx * c - dy * s
    ry = cy + dx * s + dy * c
    return _box(rx, ry)


def test_airgapped_security_headers_and_cors():
    resp = client.get("/ui")
    assert resp.status_code == 200
    assert resp.headers.get("x-content-type-options") == "nosniff"
    assert resp.headers.get("x-frame-options") == "DENY"
    assert resp.headers.get("referrer-policy") == "no-referrer"
    csp = resp.headers.get("content-security-policy", "")
    assert "connect-src 'self'" in csp
    assert "fonts.googleapis.com" not in resp.text
    assert "http://" not in resp.text and "https://" not in resp.text

    cors_resp = client.get("/api/v1/health", headers={"Origin": "https://evil.example"})
    assert cors_resp.status_code == 200
    assert "access-control-allow-origin" not in {k.lower() for k in cors_resp.headers}


def test_universal_helpers_split_consignor_and_lr_series():
    assert split_glued_words("MYSOREPAPERSUPPLIERSCORPORATION") == "MYSORE PAPER SUPPLIERS CORPORATION"
    assert split_glued_words("BHARATHIPAPERSTORES") == "BHARATHI PAPER STORES"
    b, gw, nw, ni, _ = ErodeDespatchExtractor._extract_totals("1 11975 11975\nTotal 21063.4 21142.4 13")
    assert gw == 21142.4 and ni == 13
    b2, gw2, nw2, ni2, _ = ErodeDespatchExtractor._extract_totals("1 11975 11975 25 Pm1-4\n13 21142.4 21063.4 183 Total")
    assert b2 == 183 and gw2 == 21142.4 and nw2 == 21063.4 and ni2 == 13

    spb_c, spb_f = extract_consignor_and_from("SESHASAYEE PAPER AND BOARDS LIMITED\nErode - Pallipalayam")
    assert "Seshasayee" in (spb_c or "")
    assert spb_f == "Pallipalayam"

    tp_c, tp_f = extract_consignor_and_from(
        "TAX INVOICE\nTamil Nadu Newsprint And Papers Ltd.\nFrom: Karur, Tamil Nadu\nBill To: Buyer"
    )
    assert tp_c is not None and "Tamil Nadu Newsprint" in tp_c
    assert tp_f == "Karur"

    repaired = repair_lr_by_series(["36787", "26788", "36789"])
    assert repaired[0] == ("36787", False, None)
    assert repaired[1][0] == "36788"
    assert repaired[1][1] is True
    assert repaired[1][2] and "36788" in repaired[1][2]


def test_tilted_despatch_extraction_and_generic_invoice_anchor():
    # Header slightly tilted (+4 deg) plus a footer GrossWt that must not poison table column bounds
    lines = [
        SimpleNamespace(text="Inv No", box=_tilt_box(80, 180)),
        SimpleNamespace(text="Cus Name", box=_tilt_box(220, 180)),
        SimpleNamespace(text="Des Name", box=_tilt_box(470, 180)),
        SimpleNamespace(text="Fright", box=_tilt_box(640, 180)),
        SimpleNamespace(text="Frt Amt", box=_tilt_box(730, 180)),
        SimpleNamespace(text="EWayBillNo", box=_tilt_box(820, 180)),
        SimpleNamespace(text="IRNno", box=_tilt_box(930, 180)),
        # Row 1: generic third-party invoice + glued city/weight OCR artifact + freight
        SimpleNamespace(text="INV-904512", box=_tilt_box(80, 230)),
        SimpleNamespace(text="MYSOREPAPERTRADERS", box=_tilt_box(220, 230)),
        SimpleNamespace(text="COIMBATORE|2S2", box=_tilt_box(480, 230)),
        SimpleNamespace(text="1", box=_tilt_box(640, 230)),
        SimpleNamespace(text="2504", box=_tilt_box(730, 230)),
        SimpleNamespace(text="592030972485", box=_tilt_box(820, 230)),
        # Footer decoy that used to shift column x
        SimpleNamespace(text="Godown GrossWt 1252.0 NetWt 1200.0", box=_box(50, 920)),
    ]
    rows = ErodeDespatchExtractor._extract_rows_spatial(lines)
    assert len(rows) == 1
    assert rows[0].invoice_no == "INV-904512"
    assert "COIMBATORE" in rows[0].destination.upper()
    assert rows[0].handwritten_weight_kg == 1252.0
    assert rows[0].freight_amount == 2504.0


def test_tirunelveli_extended_freight_handles_rate_and_amount():
    inv_two_nums = (
        "TAX INVOICE - TRANSPORT COPY\n"
        "Invoice No: 2260604248\n"
        "Date: 10-09-2026\n"
        "Vehicle No: TN52J3665\n"
        "L.R. No: 36785\n"
        "Packages: 10 Reels\n"
        "Gross Wt: 5096.00\n"
        "Net Wt: 4950.00\n"
        "Add: Frieght 1780.00 9072.00\n"
        "Net Claim Rs: 450000.00\n"
    )
    res_two = MaterialInvoiceExtractor.extract(inv_two_nums, page_number=1)
    assert res_two.freight_amount.value == 9072.0

    inv_one_num = (
        "TAX INVOICE - TRANSPORT COPY\n"
        "Invoice No: 2260604249\n"
        "Date: 10-09-2026\n"
        "Vehicle No: TN52J3665\n"
        "L.R. No: 36786\n"
        "Packages: 5 Reels\n"
        "Gross Wt: 1484.00\n"
        "Net Wt: 1400.00\n"
        "Add: Frieght: 2642.00\n"
        "Net Claim Rs: 120000.00\n"
    )
    res_one = MaterialInvoiceExtractor.extract(inv_one_num, page_number=2)
    assert res_one.freight_amount.value == 2642.0


def test_fuzzy_despatch_party_repair_and_date_lr_rejection():
    from backend.app.schemas.classification import BookingType
    from backend.app.schemas.erode_extraction import (
        ErodeDespatchRow,
        ErodeDespatchSheet,
        ErodeLRRow,
        ErodeLRSheet,
    )
    from backend.app.services.extraction.erode.lr_sheet_extractor import ErodeLRSheetExtractor
    from backend.app.services.grouping.erode_linker import ErodeLinker

    lr_sheet = ErodeLRSheet(
        page_number=14,
        truck_number="TN34W4316",
        date="2026-09-14",
        rows=[
            ErodeLRRow(
                lr_number="36920",
                party_name="RATNATRAYA MARKETING CO",
                invoices=["1260606082"],
                weight_kg=1000.0,
            ),
            ErodeLRRow(
                lr_number="36950",
                party_name="RATNARDyAMARKtTINUCOHUBL   25n07",
                invoices=[],
            ),
        ],
    )
    despatch = ErodeDespatchSheet(
        page_number=15,
        truck_number="TN34W4316",
        date="2026-09-14",
        rows=[
            ErodeDespatchRow(
                sl_no=1,
                invoice_no="1260606082",
                customer_name="RATNATRAYA MARKETING CO",
                destination="HUBLI",
                handwritten_weight_kg=1000.0,
                gross_weight_kg=1000.0,
            )
        ],
    )
    linked = ErodeLinker.link(lr_sheet=lr_sheet, despatch_sheet=despatch, booking_type=BookingType.GROUP)
    assert linked.consignments[1].lr_row.party_name == "RATNATRAYA MARKETING CO"
    assert linked.consignments[1].lr_row.delivery_to == "HUBLI"

    # Date fragment '1409' on a 2026-09-14 LR sheet must be rejected as an LR number
    raw_lr_text = "Truck No: TN279599\nDate: 14-09-2026\n36969 VARDHMAN PAPER AGENCY 1265020253\n1409 UMAYAL ENTERPRISES\n36967 GOUTAM IMPEX"
    ext_lr = ErodeLRSheetExtractor.extract(raw_lr_text, page_number=12)
    lr_vals = [r.lr_number for r in ext_lr.rows]
    assert "1409" not in lr_vals


def test_clahe_crop_variants_gstin_seller_and_offline_memory(tmp_path, monkeypatch):
    from PIL import Image, ImageDraw
    from backend.app.services.extraction.correction_memory import learn_party_alias, lookup_party_alias
    from backend.app.services.extraction.erode.lr_sheet_extractor import ErodeLRSheetExtractor
    from backend.app.services.extraction.tirunelveli.party_normalizer import PartyNameNormalizer

    img = Image.new("RGB", (120, 40), color="white")
    ImageDraw.Draw(img).text((10, 10), "36968", fill="black")
    variants = ErodeLRSheetExtractor._enhance_lr_crop_variants(img)
    assert len(variants) == 2
    assert variants[0].shape[:2] == (80, 240)

    # Generic third-party GST invoice without explicit 'Consignor:' label -> uses Seller block before Buyer/Bill To
    gst_inv = (
        "TAX INVOICE\n"
        "SRI KUMARAN PAPER MILLS PVT LTD\n"
        "Plot 12, Industrial Estate, Hosur - 635126\n"
        "GSTIN: 33AAACK1234A1Z5\n"
        "Bill To:\n"
        "M/S BUYER TRADERS, Madurai\n"
        "GSTIN: 33BBBBK9999B1Z2\n"
    )
    seller_name, seller_city = extract_consignor_and_from(gst_inv)
    assert seller_name is not None and "SRI KUMARAN PAPER MILLS" in seller_name.upper()
    assert seller_city == "Hosur"

    mem_file = tmp_path / "aliases.json"
    monkeypatch.setenv("CTLS_CORRECTION_MEMORY_PATH", str(mem_file))
    assert learn_party_alias("GARBLEDOCRNAME CO", "VERIFIED PAPER TRADERS") is True
    assert lookup_party_alias("GARBLEDOCRNAME CO") == "VERIFIED PAPER TRADERS"
    assert PartyNameNormalizer.normalize("GARBLEDOCRNAME CO") == "VERIFIED PAPER TRADERS"
