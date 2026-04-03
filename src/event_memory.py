"""
🏭 MONDAY FACTORY v2 — Mémoire des événements
Enregistre chaque événement et son résultat pour calibrer les positions futures.
"""

import json
import os
import logging
from datetime import datetime
from typing import Optional, List

logger = logging.getLogger("monday_factory.memory")


class EventMemory:
    """
    Base de données locale des événements passés et de leurs résultats.
    Permet de calibrer les tailles de positions et les attentes de P&L
    basé sur des événements similaires dans le passé.
    """

    def __init__(self, config: dict):
        self.cfg = config
        self.db_file = config.get("database_file", "event_memory.json")
        self.min_events = config.get("min_events_for_calibration", 5)
        self.events: List[dict] = []
        self._load()

    def _load(self):
        """Charge la base depuis le fichier JSON."""
        if os.path.exists(self.db_file):
            try:
                with open(self.db_file, "r") as f:
                    self.events = json.load(f)
                logger.info(f"📚 Mémoire chargée: {len(self.events)} événements")
            except Exception as e:
                logger.error(f"Erreur chargement mémoire: {e}")
                self.events = []
        else:
            self.events = []

    def _save(self):
        """Sauvegarde la base dans le fichier JSON."""
        try:
            with open(self.db_file, "w") as f:
                json.dump(self.events, f, indent=2)
        except Exception as e:
            logger.error(f"Erreur sauvegarde mémoire: {e}")

    def record_event(self, event: dict):
        """
        Enregistre un événement et ses résultats.
        event = {
            date, event_type, score, direction, mode,
            ia_correct, price_confirmed, consensus,
            trades: [{pair, direction, pnl, entry, exit}],
            total_pnl, description
        }
        """
        event["recorded_at"] = datetime.utcnow().isoformat()
        self.events.append(event)
        self._save()
        logger.info(f"📝 Événement enregistré: {event.get('event_type')} "
                   f"P&L=${event.get('total_pnl', 0):+.2f}")

    def get_similar_events(self, event_type: str) -> List[dict]:
        """Retrouve les événements similaires dans le passé."""
        return [e for e in self.events if e.get("event_type") == event_type]

    def get_calibration(self, event_type: str) -> Optional[dict]:
        """
        Retourne des paramètres calibrés basés sur les événements passés similaires.
        Retourne None si pas assez de données.
        """
        similar = self.get_similar_events(event_type)
        if len(similar) < self.min_events:
            logger.info(f"📚 Pas assez d'événements '{event_type}' ({len(similar)}/{self.min_events})")
            return None

        # Calculer les stats
        pnls = [e.get("total_pnl", 0) for e in similar]
        win_rate = len([p for p in pnls if p > 0]) / len(pnls)
        avg_pnl = sum(pnls) / len(pnls)
        avg_win = sum(p for p in pnls if p > 0) / max(len([p for p in pnls if p > 0]), 1)
        avg_loss = sum(p for p in pnls if p < 0) / max(len([p for p in pnls if p < 0]), 1)

        # Taux de confirmation prix
        confirmed = [e for e in similar if e.get("price_confirmed")]
        confirm_rate = len(confirmed) / len(similar) if similar else 0

        # Taux de succès IA
        ia_correct = [e for e in similar if e.get("ia_correct")]
        ia_rate = len(ia_correct) / len(similar) if similar else 0

        calibration = {
            "event_type": event_type,
            "sample_size": len(similar),
            "win_rate": round(win_rate, 2),
            "avg_pnl": round(avg_pnl, 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "price_confirm_rate": round(confirm_rate, 2),
            "ia_accuracy": round(ia_rate, 2),
            # Recommandation de sizing
            "size_multiplier": min(1.5, max(0.5, win_rate * 1.5)),
        }

        logger.info(f"📚 Calibration '{event_type}': WR={win_rate:.0%} avgP&L=${avg_pnl:.0f} "
                   f"size_mult={calibration['size_multiplier']:.2f}")
        return calibration

    def get_ia_accuracy_history(self) -> dict:
        """Retourne l'historique de précision de l'IA."""
        if not self.events:
            return {"total": 0, "correct": 0, "accuracy": 0}

        total = len(self.events)
        correct = len([e for e in self.events if e.get("ia_correct")])
        return {
            "total": total,
            "correct": correct,
            "accuracy": round(correct / total, 2) if total > 0 else 0,
            "last_10": [e.get("ia_correct") for e in self.events[-10:]],
        }

    def get_summary(self) -> str:
        """Résumé de la mémoire pour logging."""
        if not self.events:
            return "📚 Mémoire vide — 0 événements"

        total_pnl = sum(e.get("total_pnl", 0) for e in self.events)
        win_rate = len([e for e in self.events if e.get("total_pnl", 0) > 0]) / len(self.events)
        ia_acc = self.get_ia_accuracy_history()

        return (f"📚 Mémoire: {len(self.events)} événements | "
                f"P&L cumulé: ${total_pnl:+.0f} | WR: {win_rate:.0%} | "
                f"IA accuracy: {ia_acc['accuracy']:.0%}")
