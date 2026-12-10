root@trading-bot:~# trading-bot status
{
  "bars": [
    {
      "timeframe": "1Day",
      "symbols": 25,
      "rows": 12550,
      "first": "2024-12-09T05:00:00Z",
      "last": "2026-12-09T05:00:00Z"
    },
    {
      "timeframe": "1Hour",
      "symbols": 25,
      "rows": 4610,
      "first": "2026-11-06T13:00:00Z",
      "last": "2026-12-10T19:00:00Z"
    }
  ],
  "news": {
    "articles": 1369,
    "first": "2026-11-06T11:31:34Z",
    "last": "2026-12-10T19:02:57Z"
  },
  "news_links": 1369,
  "hourly_sessions": {
    "mixed": 600,
    "post": 203,
    "pre": 307,
    "regular": 3500
  },
  "calendar": {
    "trading_days": 754,
    "first": "2024-12-06",
    "last": "2027-12-09"
  },
  "last_fetches": [
    {
      "id": 1490,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:12Z",
      "symbols": "QQQ",
      "error": null
    },
    {
      "id": 1489,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "backfill",
      "status": "ok",
      "rows": 0,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "SPY",
      "error": null
    },
    {
      "id": 1488,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "CRM",
      "error": null
    },
    {
      "id": 1487,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "ORCL",
      "error": null
    },
    {
      "id": 1486,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "AMD",
      "error": null
    },
    {
      "id": 1485,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "NFLX",
      "error": null
    },
    {
      "id": 1484,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "HD",
      "error": null
    },
    {
      "id": 1483,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 1,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "COST",
      "error": null
    },
    {
      "id": 1482,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 2,
      "started_at": "2026-12-10T19:30:11Z",
      "symbols": "PG",
      "error": null
    },
    {
      "id": 1481,
      "job": "fetch",
      "kind": "news",
      "timeframe": null,
      "mode": "incremental",
      "status": "ok",
      "rows": 2,
      "started_at": "2026-12-10T19:30:10Z",
      "symbols": "WMT",
      "error": null
    }
  ]
}

root@trading-bot:~# systemctl list-timers 'bot-*' --no-pager
NEXT                 LEFT LAST               PASSED UNIT             ACTIVATES
Thu 2026-12-1...    20min Thu 2026-12-1... 9min ago bot-fetch.timer  bot-fetch.service
Thu 2026-12-1... 2h 20min Wed 2026-12-0...  21h ago bot-daily.timer  bot-daily.service
Thu 2026-12-1... 3h 20min Wed 2026-12-0...  20h ago bot-backup.timer bot-backup.ser...

3 timers listed.
Pass --all to see loaded but inactive timers, too.

root@trading-bot:~# journalctl -u 'bot-*' -p warning --since -7d --no-pager | tail -30
-- No entries -

root@trading-bot:~# sqlite3 -readonly /opt/trading-bot/data/bot.db "
SELECT job, kind, status, COUNT(*) n, MAX(started_at) zuletzt FROM fetch_log GROUP BY 1,2,3 ORDER BY 1,2,3;
SELECT trade_date, COUNT(DISTINCT symbol) symbole, COUNT(*) kerzen FROM bars
 WHERE timeframe='1Hour' AND trade_date >= date('now','-7 day') GROUP BY 1;
SELECT date(created_at) tag, COUNT(*) news FROM news WHERE created_at >= date('now','-7 day') GROUP BY 1;"
daily|bars|ok|8|2026-12-09T22:00:09Z
daily|calendar|ok|4|2026-12-09T22:00:08Z
daily|news|ok|100|2026-12-09T22:00:13Z
fetch|bars|ok|53|2026-12-10T19:30:08Z
fetch|news|ok|1325|2026-12-10T19:30:12Z
2026-12-03|25|195
2026-12-04|25|198
2026-12-07|25|196
2026-12-08|25|192
2026-12-09|25|192
2026-12-10|25|163
2026-12-03|58
2026-12-04|50
2026-12-05|10
2026-12-06|10
2026-12-07|40
2026-12-08|68
2026-12-09|55
2026-12-10|46-
