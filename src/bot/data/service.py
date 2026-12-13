"""Abruflogik: Was fehlt? -> abrufen -> per Upsert speichern -> fetch_log schreiben.

Jede Datenart hat ein festes `start_date` (config `data.*.start_date`), kein rollierendes Fenster.

Modi pro Timeframe:
- BACKFILL:     ab start_date bis jetzt laden, z. B. beim ersten Lauf.
- FULL_REFRESH: ab start_date bis jetzt neu laden und überschreiben. Nötig bei adjustment != raw,
                weil Alpaca bei Splits/Dividenden die ganze Historie ändert, auch die der
                Stundenkerzen. Da start_date fest ist, wird immer die gesamte gespeicherte
                Historie bereinigt.
- INCREMENTAL:  ab der letzten gespeicherten Kerze (minus eine Kerze Überlappung, damit eine
                beim letzten Lauf noch unfertige Kerze korrigiert wird). Symbole ohne Daten
                bekommen automatisch einen Backfill.

Kerzen werden in Zeitblöcken von höchstens einem Kalenderjahr (UTC) abgefragt, je Block ein
eigener fetch_log-Eintrag. Alpaca liefert IEX-Stundenkerzen nur etwa einen Monat pro Seite;
ein Full Refresh über mehrere Jahre sind über 1000 Seiten. Schlägt ein Block fehl, wird nur
dieser wiederholt, nicht die ganze Historie.

News werden nie bereinigt und laufen daher immer inkrementell: ab dem Ende des letzten
erfolgreichen Abrufs genau dieser Ticker (fetch_log) minus 1 h Überlappung. So entsteht keine
Lücke, und Symbole ohne News (z. B. SPY) werden nicht bei jedem Lauf komplett neu geladen.
Ändern sich die News-Aliase eines Symbols, gibt es für die neue Ticker-Kombination noch keinen
Abruf -> Backfill ab start_date.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from bot.config import AppConfig, TimeframeConfig
from bot.data.market_calendar import SessionSource
from bot.data.source import MarketDataSource
from bot.models import FetchLogEntry, FetchMode, FetchStatus, NewsItem, Timeframe
from bot.storage.repository import Storage
from bot.timeutil import utcnow

log = logging.getLogger(__name__)

NEWS_OVERLAP = timedelta(hours=1)


@dataclass
class RunReport:
    bars_inserted: int = 0
    bars_updated: int = 0
    news_inserted: int = 0
    news_updated: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return bool(self.errors)


def _batches(items: Sequence[str], size: int) -> Iterator[list[str]]:
    for i in range(0, len(items), size):
        yield list(items[i : i + size])


def year_chunks(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """[start, end] an Jahresgrenzen (01.01. 00:00 UTC) teilen. Grenzen gehören zu beiden
    Blöcken; die doppelt gelieferte Kerze überschreibt sich per Upsert selbst."""
    chunks = []
    lo = start
    while True:
        boundary = datetime(lo.astimezone(UTC).year + 1, 1, 1, tzinfo=UTC)
        if boundary >= end:
            chunks.append((lo, end))
            return chunks
        chunks.append((lo, boundary))
        lo = boundary


class DataService:
    def __init__(
        self,
        config: AppConfig,
        source: MarketDataSource,
        storage: Storage,
        *,
        job: str,
        calendar: SessionSource | None = None,
        clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.config = config
        self.source = source
        self.calendar = calendar
        self.storage = storage
        self.job = job
        self.clock = clock
        self.report = RunReport()

    # ------------------------------------------------------------------ jobs

    def backfill(self, symbols: Sequence[str], *, news: bool = True) -> RunReport:
        self.sync_calendar()
        self.update_bars(Timeframe.DAY, FetchMode.BACKFILL, symbols)
        self.update_bars(Timeframe.HOUR, FetchMode.BACKFILL, symbols)
        if news:
            self.update_news(symbols, FetchMode.BACKFILL)
        return self.report

    def daily(self, symbols: Sequence[str], *, news: bool = True) -> RunReport:
        """Nach Börsenschluss: Kerzen je nach `full_refresh` neu geladen oder inkrementell."""
        self.sync_calendar()
        for tf in (Timeframe.DAY, Timeframe.HOUR):
            mode = (
                FetchMode.FULL_REFRESH if self._tf_cfg(tf).full_refresh else FetchMode.INCREMENTAL
            )
            self.update_bars(tf, mode, symbols)
        if news:
            self.update_news(symbols, FetchMode.INCREMENTAL)
        return self.report

    def intraday(self, symbols: Sequence[str], *, news: bool = True) -> RunReport:
        """Während der Handelszeit: Stundenkerzen + News, inkrementell."""
        self.update_bars(Timeframe.HOUR, FetchMode.INCREMENTAL, symbols)
        if news:
            self.update_news(symbols, FetchMode.INCREMENTAL)
        return self.report

    def log_skipped(self, symbols: Sequence[str], reason: str) -> None:
        log_id = self.storage.log_start(
            FetchLogEntry(self.job, "bars", FetchMode.INCREMENTAL, list(symbols), Timeframe.HOUR)
        )
        self.storage.log_finish(log_id, FetchStatus.SKIPPED, rows=0, error=reason)
        log.info("Übersprungen: %s", reason)

    # -------------------------------------------------------------- calendar

    def sync_calendar(self) -> None:
        """Marktkalender speichern: ab dem frühesten start_date + `calendar_days_ahead` Tage.

        Genutzt vom View bars_with_session und von `bot fetch` (Ist gerade Handelszeit?).
        Es wird immer das ganze Fenster neu geschrieben (ein Request): Ein ausgefallener Abruf heilt
        sich so beim nächsten Lauf, und Alpaca-Korrekturen (z. B. neu angesetzte Schließtage)
        kommen automatisch an. Bewusst ohne Mo–Fr-Fallback, damit nie geratene Zeiten in der DB
        landen.
        """
        if self.calendar is None:
            return
        now = self.clock()
        tz = self.config.market.tz
        start = self.config.data.earliest_start(tz)
        end = now + timedelta(days=self.config.market.calendar_days_ahead)
        log_id = self.storage.log_start(
            FetchLogEntry(self.job, "calendar", FetchMode.FULL_REFRESH, [], None, start, end)
        )
        try:
            sessions = self.calendar.sessions(
                start.astimezone(tz).date(), end.astimezone(tz).date()
            )
            rows = self.storage.upsert_market_sessions(sessions)
        except Exception as exc:
            self._fail(log_id, "Marktkalender", exc)
            return
        self.storage.log_finish(log_id, FetchStatus.OK, rows=rows)
        log.info("Marktkalender: %d Handelstage gespeichert", rows)

    # ------------------------------------------------------------------ bars

    def _tf_cfg(self, timeframe: Timeframe) -> TimeframeConfig:
        return self.config.data.daily if timeframe is Timeframe.DAY else self.config.data.hourly

    def _window_end(self) -> datetime:
        return self.clock() - timedelta(minutes=self.config.data.end_delay_minutes)

    def plan_bar_requests(
        self, timeframe: Timeframe, mode: FetchMode, symbols: Sequence[str]
    ) -> list[tuple[FetchMode, datetime, list[str]]]:
        """Liefert (Modus, Start, Symbole)-Gruppen. Öffentlich, damit testbar."""
        window_start = self._tf_cfg(timeframe).start(self.config.market.tz)
        if mode is not FetchMode.INCREMENTAL:
            return [(mode, window_start, list(symbols))]

        missing: list[str] = []
        existing: list[str] = []
        earliest: datetime | None = None
        for symbol in symbols:
            latest = self.storage.latest_bar_ts(symbol, timeframe)
            if latest is None:
                missing.append(symbol)
                continue
            existing.append(symbol)
            start = max(latest - timeframe.delta, window_start)
            earliest = start if earliest is None else min(earliest, start)

        groups: list[tuple[FetchMode, datetime, list[str]]] = []
        if existing and earliest is not None:
            groups.append((FetchMode.INCREMENTAL, earliest, existing))
        if missing:
            groups.append((FetchMode.BACKFILL, window_start, missing))
        return groups

    def update_bars(self, timeframe: Timeframe, mode: FetchMode, symbols: Sequence[str]) -> None:
        end = self._window_end()
        feed, adjustment = self.config.alpaca.feed, self.config.alpaca.adjustment
        for group_mode, group_start, group in self.plan_bar_requests(timeframe, mode, symbols):
            for chunk, (start, stop) in (
                (c, r)
                for c in _batches(group, self.config.data.bars_batch_size)
                for r in year_chunks(group_start, end)
            ):
                entry = FetchLogEntry(self.job, "bars", group_mode, chunk, timeframe, start, stop)
                log_id = self.storage.log_start(entry)
                try:
                    bars = self.source.get_bars(chunk, timeframe, start, stop)
                    result = self.storage.upsert_bars(bars, feed=feed, adjustment=adjustment)
                except Exception as exc:
                    what = f"bars {timeframe} {group_mode} {start.date()}–{stop.date()}"
                    self._fail(log_id, f"{what} {','.join(chunk)}", exc)
                    continue
                self.storage.log_finish(log_id, FetchStatus.OK, rows=result.total)
                self.report.bars_inserted += result.inserted
                self.report.bars_updated += result.updated
                log.info(
                    "Bars %s [%s] %s: %d neu, %d aktualisiert (%s bis %s)",
                    timeframe,
                    group_mode,
                    ",".join(chunk),
                    result.inserted,
                    result.updated,
                    start.date(),
                    stop.date(),
                )
                empty = set(chunk) - {b.symbol for b in bars}
                if empty and group_mode is not FetchMode.INCREMENTAL:
                    log.warning(
                        "Keine %s-Bars erhalten für: %s", timeframe, ",".join(sorted(empty))
                    )

    # ------------------------------------------------------------------ news

    def update_news(self, symbols: Sequence[str], mode: FetchMode) -> None:
        end = self._window_end()
        window_start = self.config.data.news.start(self.config.market.tz)
        for symbol in symbols:
            query = self.config.news_query_symbols(symbol)
            # Maßgeblich ist nur der eigene erfolgreiche Abruf (auch ein leerer), nicht die
            # jüngste News: Die kann aus dem Abruf eines anderen Symbols stammen, das ältere
            # News dieses Symbols wären dann nie geladen worden.
            known = (
                self.storage.last_ok_range_end("news", query)
                if mode is FetchMode.INCREMENTAL
                else None
            )
            symbol_mode: FetchMode
            if known is None:
                symbol_mode = FetchMode.BACKFILL if mode is FetchMode.INCREMENTAL else mode
                start = window_start
            else:
                symbol_mode = FetchMode.INCREMENTAL
                start = max(known - NEWS_OVERLAP, window_start)

            log_id = self.storage.log_start(
                FetchLogEntry(self.job, "news", symbol_mode, query, None, start, end)
            )
            try:
                items = [self._canonical(n) for n in self.source.get_news(query, start, end)]
                result = self.storage.upsert_news(items)
            except Exception as exc:
                self._fail(log_id, f"news {symbol}", exc)
                continue
            self.storage.log_finish(log_id, FetchStatus.OK, rows=result.total)
            self.report.news_inserted += result.inserted
            self.report.news_updated += result.updated
            log.info(
                "News %s [%s]: %d neu, %d bekannt",
                symbol,
                symbol_mode,
                result.inserted,
                result.updated,
            )

    def _canonical(self, item: NewsItem) -> NewsItem:
        """News-Aliase (z. B. GOOG) auf das Watchlist-Symbol (GOOGL) abbilden."""
        alias_map = self.config.news_alias_map
        if not alias_map or not any(s in alias_map for s in item.symbols):
            return item
        mapped = dict.fromkeys(alias_map.get(s, s) for s in item.symbols)
        return replace(item, symbols=tuple(mapped))

    # --------------------------------------------------------------- helpers

    def _fail(self, log_id: int, what: str, exc: Exception) -> None:
        message = f"{type(exc).__name__}: {exc}"
        self.storage.log_finish(log_id, FetchStatus.ERROR, error=message[:2000])
        self.report.errors.append(f"{what}: {message}")
        log.error("Fehler bei %s: %s", what, message)
