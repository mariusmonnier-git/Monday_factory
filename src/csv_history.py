"""
📊 CSV HISTORY — Monday Factory v2

Stockage historique structuré des événements IA et des trades.
Remplace / complète event_memory.json pour un historique plus riche,
analysable avec pandas / Vectorbt pour des backtests précis.

Deux fichiers CSV :
    ia_events.csv  — Un enregistrement par cycle IA (chaque weekend)
    trades.csv     — Un enregistrement par trade exécuté

Usage backtest avec Vectorbt :
    from csv_history import CSVHistory
    import config
    h = CSVHistory(config.CSV_HISTORY)
    trades_df = h.get_dataframe("trades")
    ia_df     = h.get_dataframe("ia_events")

Usage self-learning (local model) :
    training_data = h.get_training_data(min_rows=5)
    local_model.update_from_outcomes(training_data)
"""

import csv
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger("monday_factory.csv_history")

# ─── Schémas des colonnes ─────────────────────────────────────────────────────

IA_EVENTS_COLS = [
    # Contexte
    "timestamp", "cycle_date",
    "news_count", "top_news_title", "top_news_source",
    # Votes par modèle (score + direction)
    "score_finbert", "dir_finbert",
    "score_phi3",    "dir_phi3",
    "score_local",   "dir_local",
    "score_keywords","dir_keywords",
    "score_claude",  "dir_claude",
    "score_gpt",     "dir_gpt",
    # Résultat agrégé
    "final_score", "direction", "event_type", "mode",
    "consensus", "conviction",
    # Outcome (rempli après clôture des trades)
    "ia_correct", "outcome_pnl_net",
]

TRADES_COLS = [
    # Contexte
    "timestamp", "cycle_date",
    # Trade
    "pair", "direction", "strategy", "leverage",
    "entry_price", "exit_price", "size_usdc",
    # P&L
    "pnl_gross_usdc", "pnl_net_usdc",
    # Frais détaillés
    "fees_entry_usdc", "fees_exit_usdc",
    "fees_spread_usdc", "fees_slippage_usdc",
    "fees_funding_usdc", "total_fees_usdc",
    # Contexte IA
    "ia_score", "ia_direction", "ia_event_type", "ia_mode",
    # Méta
    "reason_entry", "reason_exit", "status",
    "opened_at", "closed_at",
]


class CSVHistory:
    """
    Gestion de l'historique CSV des événements IA et trades.

    Intégration dans main.py :
        from csv_history import CSVHistory
        self.csv_history = CSVHistory(config.CSV_HISTORY)
        # Dans run() après analyze_multi_model() :
        self.csv_history.record_ia_event(news, ia_result["votes"], ia_result)
        # Dans phase5_report() :
        for r in self.results:
            self.csv_history.record_trade(r, self.ia_result)
        self.csv_history.update_ia_outcome(
            cycle_date=datetime.now(self.tz).strftime("%Y-%m-%d"),
            ia_correct=total_pnl_net > 0,
            pnl_net=total_pnl_net,
        )
    """

    def __init__(self, config: dict):
        self.data_dir = Path(config.get("data_dir", "."))
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.ia_path     = self.data_dir / "ia_events.csv"
        self.trades_path = self.data_dir / "trades.csv"

        self._ensure_headers()

    def _ensure_headers(self):
        for path, cols in [
            (self.ia_path,     IA_EVENTS_COLS),
            (self.trades_path, TRADES_COLS),
        ]:
            if not path.exists():
                with open(path, "w", newline="", encoding="utf-8") as f:
                    csv.DictWriter(f, fieldnames=cols).writeheader()
                logger.info(f"[CSVHistory] Fichier initialisé: {path}")

    # ─── ENREGISTREMENT ───────────────────────────────────────────────────────

    def record_ia_event(
        self,
        news:   List[dict],
        votes:  List[dict],
        result: dict,
    ) -> None:
        """
        Enregistre un cycle IA complet (news + votes + décision finale).
        Appelé après analyze_multi_model() dans run() / run_with_news().
        """
        top_news = sorted(news, key=lambda x: -x.get("reliability", 0))[:1]

        row: Dict[str, Any] = {col: "" for col in IA_EVENTS_COLS}
        row["timestamp"]        = datetime.utcnow().isoformat()
        row["cycle_date"]       = datetime.utcnow().strftime("%Y-%m-%d")
        row["news_count"]       = len(news)
        row["top_news_title"]   = (top_news[0].get("title", "")[:200]
                                   if top_news else "")
        row["top_news_source"]  = (top_news[0].get("source", "")
                                   if top_news else "")

        # Votes par modèle
        for v in votes:
            m = v.get("model", "")
            if m in ("finbert", "phi3", "local", "keywords", "claude", "gpt"):
                row[f"score_{m}"] = round(float(v.get("score", 0)), 3)
                row[f"dir_{m}"]   = v.get("direction", "")

        # Résultat agrégé
        row["final_score"] = result.get("score", 0)
        row["direction"]   = result.get("direction", "")
        row["event_type"]  = result.get("event_type", "")
        row["mode"]        = result.get("mode", "")
        row["consensus"]   = "1" if result.get("consensus") else "0"
        row["conviction"]  = round(float(result.get("conviction", 0)), 3)
        row["ia_correct"]      = ""
        row["outcome_pnl_net"] = ""

        self._append(self.ia_path, IA_EVENTS_COLS, row)
        logger.info(
            f"[CSVHistory] Événement IA enregistré — "
            f"{row['cycle_date']} score={row['final_score']} mode={row['mode']}"
        )

    def record_trade(
        self,
        trade_result,
        ia_result: Optional[dict] = None,
    ) -> None:
        """
        Enregistre un trade clôturé (TradeResult de exchange.py + contexte IA).
        Appelé dans phase5_report() pour chaque trade de self.results.
        """
        row: Dict[str, Any] = {col: "" for col in TRADES_COLS}
        row["timestamp"]  = datetime.utcnow().isoformat()
        row["cycle_date"] = datetime.utcnow().strftime("%Y-%m-%d")

        # Champs TradeResult
        row["pair"]               = trade_result.pair
        row["direction"]          = trade_result.direction
        row["strategy"]           = getattr(trade_result, "strategy", "")
        row["entry_price"]        = trade_result.entry_price
        row["exit_price"]         = trade_result.exit_price
        row["size_usdc"]          = trade_result.size_usdc
        row["pnl_gross_usdc"]     = trade_result.pnl_usdc
        row["pnl_net_usdc"]       = trade_result.pnl_net_usdc
        row["fees_entry_usdc"]    = trade_result.fees_entry_usdc
        row["fees_exit_usdc"]     = trade_result.fees_exit_usdc
        row["fees_spread_usdc"]   = trade_result.fees_spread_usdc
        row["fees_slippage_usdc"] = trade_result.fees_slippage_usdc
        row["fees_funding_usdc"]  = trade_result.fees_funding_usdc
        row["total_fees_usdc"]    = trade_result.total_fees_usdc
        row["reason_entry"]       = getattr(trade_result, "reason_entry", "")
        row["reason_exit"]        = trade_result.reason_exit
        row["status"]             = trade_result.status
        row["opened_at"]          = trade_result.opened_at
        row["closed_at"]          = trade_result.closed_at

        # Contexte IA
        if ia_result:
            row["ia_score"]      = ia_result.get("score", "")
            row["ia_direction"]  = ia_result.get("direction", "")
            row["ia_event_type"] = ia_result.get("event_type", "")
            row["ia_mode"]       = ia_result.get("mode", "")

        self._append(self.trades_path, TRADES_COLS, row)

    def update_ia_outcome(
        self,
        cycle_date: str,
        ia_correct: bool,
        pnl_net: float,
    ) -> None:
        """
        Met à jour l'outcome du dernier cycle IA non labelé pour ce cycle_date.
        Appelé dans phase5_report() après calcul du P&L total.

        Args:
            cycle_date : "YYYY-MM-DD" du cycle à mettre à jour
            ia_correct : True si le P&L net global est positif
            pnl_net    : P&L net total du cycle (en USDC)
        """
        rows = self._read_all(self.ia_path, IA_EVENTS_COLS)
        updated = False

        for row in reversed(rows):
            if (row.get("cycle_date") == cycle_date
                    and row.get("ia_correct") == ""):
                row["ia_correct"]    = "1" if ia_correct else "0"
                row["outcome_pnl_net"] = round(pnl_net, 2)
                updated = True
                break

        if updated:
            self._write_all(self.ia_path, IA_EVENTS_COLS, rows)
            logger.info(
                f"[CSVHistory] Outcome IA mis à jour — "
                f"{cycle_date} correct={ia_correct} pnl_net={pnl_net:.2f}"
            )

    # ─── LECTURE / ANALYSE ────────────────────────────────────────────────────

    def get_training_data(self, min_rows: int = 5) -> List[dict]:
        """
        Retourne les événements IA labélisés au format compatible avec
        LocalSentimentModel.update_from_outcomes().

        Format retourné :
            [{"description": str, "direction": str, "event_type": str,
              "mode": str, "total_pnl": float, "ia_correct": bool}, ...]
        """
        rows = self._read_all(self.ia_path, IA_EVENTS_COLS)
        labeled = [
            r for r in rows
            if r.get("ia_correct") in ("0", "1")
            and r.get("top_news_title", "").strip()
        ]

        if len(labeled) < min_rows:
            logger.debug(
                f"[CSVHistory] {len(labeled)} exemples labélisés "
                f"(min requis: {min_rows})"
            )
            return []

        return [
            {
                "description": r.get("top_news_title", ""),
                "direction":   r.get("direction", "neutral"),
                "event_type":  r.get("event_type", "none"),
                "mode":        r.get("mode", "SKIP"),
                "total_pnl":   _safe_float(r.get("outcome_pnl_net")),
                "ia_correct":  r.get("ia_correct") == "1",
            }
            for r in labeled
        ]

    def get_stats(self) -> dict:
        """Statistiques globales de l'historique (pour le rapport)."""
        ia_rows    = self._read_all(self.ia_path,     IA_EVENTS_COLS)
        trade_rows = self._read_all(self.trades_path, TRADES_COLS)

        labeled  = [r for r in ia_rows if r.get("ia_correct") in ("0", "1")]
        correct  = [r for r in labeled if r.get("ia_correct") == "1"]

        pnl_nets = [_safe_float(r.get("pnl_net_usdc")) for r in trade_rows]
        fees     = [_safe_float(r.get("total_fees_usdc")) for r in trade_rows]

        return {
            "ia_events_total":    len(ia_rows),
            "ia_events_labeled":  len(labeled),
            "ia_accuracy":        round(len(correct) / max(len(labeled), 1), 3),
            "trades_total":       len(trade_rows),
            "total_pnl_net":      round(sum(pnl_nets), 2),
            "total_fees":         round(sum(fees), 2),
            "avg_pnl_per_trade":  round(sum(pnl_nets) / max(len(pnl_nets), 1), 2),
        }

    def get_dataframe(self, table: str = "trades"):
        """
        Retourne un DataFrame pandas prêt pour Vectorbt / analyse.

        Args:
            table : "trades" ou "ia_events"

        Raises:
            ImportError si pandas n'est pas installé.

        Exemple Vectorbt :
            df = h.get_dataframe("trades")
            df["opened_at"] = pd.to_datetime(df["opened_at"])
            df = df.set_index("opened_at").sort_index()
        """
        try:
            import pandas as pd
        except ImportError:
            raise ImportError(
                "pandas requis pour get_dataframe(). "
                "Installer : pip install pandas"
            )

        path = self.trades_path if table == "trades" else self.ia_path
        if not path.exists():
            import pandas as pd
            return pd.DataFrame()

        df = pd.read_csv(path)

        # Conversions numériques automatiques
        numeric_cols = [
            c for c in df.columns
            if any(x in c for x in ("score", "pnl", "fee", "price", "usdc",
                                    "conviction", "news_count", "leverage"))
        ]
        for col in numeric_cols:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        return df

    # ─── UTILITAIRES INTERNES ─────────────────────────────────────────────────

    def _append(self, path: Path, cols: List[str], row: dict) -> None:
        with open(path, "a", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            writer.writerow(row)

    def _read_all(self, path: Path, cols: List[str]) -> List[dict]:
        if not path.exists():
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                return list(csv.DictReader(f))
        except Exception as e:
            logger.error(f"[CSVHistory] Erreur lecture {path.name}: {e}")
            return []

    def _write_all(
        self,
        path: Path,
        cols: List[str],
        rows: List[dict],
    ) -> None:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val) if val not in (None, "", "nan") else default
    except (TypeError, ValueError):
        return default
