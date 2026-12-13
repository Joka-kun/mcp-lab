## Context

The verified export already checks the current ownership attempt, approval, project binding and exact tree. Large responses can fail at a client or transport boundary.

## Decisions

Serialize the existing export deterministically as UTF-8 JSON, then split into 8192-byte Base64 pages. Require the previous full digest for any continuation. Re-run existing checks and snapshot on every call; never persist another mutable export or allow raw file paths. Keep the existing unpaged response unchanged.

## Risks

Repeated reconstruction costs more than one full export. Use the optional fallback only when needed. A changed payload requires restart; no partial response authorizes publication.
