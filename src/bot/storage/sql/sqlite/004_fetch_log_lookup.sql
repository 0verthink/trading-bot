-- 004: Index für "letzter erfolgreicher Abruf dieser Symbole" (inkrementelle News-Basis).
-- fetch_log wächst um einige hundert Zeilen pro Tag; ohne Index wäre das ein Full Scan pro Symbol.

CREATE INDEX idx_fetch_log_kind_symbols ON fetch_log (kind, symbols, status, range_end);
