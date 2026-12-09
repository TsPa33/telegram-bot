# Aleto parser of CarPot Catalogue Studio

Unchanged copies of `tools/local-aleto/*.py` from commit `0b530f302b6d2233576c546492301ddc93529a75`, the source of the
Windows build of Catalogue Studio from 30 November 2026. `SHA256SUMS` fixes the content (LF line ends) and a test checks it.

Do not edit these files. To update the parser, copy the modules from a newer Studio commit and replace `SHA256SUMS`.
Only `collector.py` is called, and only `SourceClient`, `decode_html_page`, `extract_page`, `source_blocked`; the other
modules are its imports. No graphical module is included.
