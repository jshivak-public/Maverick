MAVERICK FPV ROLE/GATE FIX
==========================

Base repository
---------------
This changes-only overlay was built against the exact uploaded repository:
  mav_yc_26(2).zip

What actually happened
----------------------
The Schematic screen did not call /api/schematic/generate/stream because the
latest architecture was not released. The backend generation log ended with two
structural blockers:

1. Lost-model buzzer was incorrectly treated as a raw electrical load requiring
   an external driver.
2. Gemfan Hurricane 51466 propeller set was incorrectly treated as an electrical
   actuator requiring a load-driver path.

The frontend gate was therefore behaving correctly. /api/auditor/run only
reviews the graph; it does not apply a repair. The repair endpoint is
/api/auditor/resolve-safe.

Root-cause corrections
----------------------
- Passive propellers/mechanical loads now override stale generated
  canonical_role=actuator/load metadata.
- Passive mechanical loads are excluded from electrical driver-path checks.
- IDs such as propeller_set and labels with spaces/hyphens normalize to the same
  mechanical-load identity.
- Active lost-model/recovery buzzer modules with supply, return, and control
  terminals are recognized as self-contained powered modules.
- BUZ-, BZ-, BEEP-, CTRL-, and ENABLE-style control terminals are recognized.
- Raw two-terminal piezo/buzzer loads still require a real driver and remain
  blocked when no driver exists.

Apply
-----
Extract this ZIP directly over the repository root so the backend/ paths merge.
No .env changes are required.

Restart both Flask and Vite, hard-refresh the browser, and generate a NEW
architecture. Existing blocked candidates retain their old validator ledger and
will not automatically reclassify themselves.

Expected behavior
-----------------
The same FPV request should no longer produce the false propeller-driver or
lost-model-buzzer-driver findings. When the final architecture reaches zero
structural blockers and is released, clicking Generate Schematic should produce:

  POST /api/schematic/generate/stream

A mere /api/auditor/run request is a review, not a repair.
