"""
🏦 FINBERT MODEL — Monday Factory v2

FinBERT (ProsusAI/finbert) : modèle BERT pré-entraîné sur 1.8M de phrases
financières (Reuters/Bloomberg). Spécialisé sur le sentiment financier
anglophone (positive / negative / neutral).

RAM : ~440 MB
Complémentarité avec Phi-3 :
  • FinBERT  → fort sur les news économiques standards (Fed, ECB, résultats)
  • Phi-3    → fort sur la géopolitique et les événements complexes

Installation :
    pip install transformers torch
    (Le modèle ProsusAI/finbert est téléchargé automatiquement lors du 1er run)
"""

import logging
from typing import List, Optional

logger = logging.getLogger("monday_factory.finbert")


class FinBERTModel:
    """
    Voter FinBERT — sentiment financier NLP.
    Retourne le même format que les autres voters :
        {score, direction, event_type, reason, confidence, model}
    """

    MODEL_NAME = "ProsusAI/finbert"

    def __init__(self, config: dict):
        self.cfg = config
        self._pipeline = None
        self._available = False
        self._load()

    # ─── Chargement ───────────────────────────────────────────────────────────

    def _load(self):
        """Charge le pipeline transformers. Télécharge ~440 MB au 1er appel."""
        try:
            from transformers import pipeline
            import torch

            device = 0 if torch.cuda.is_available() else -1
            device_str = "GPU" if device == 0 else "CPU"

            logger.info(
                f"[FinBERT] Chargement {self.MODEL_NAME} sur {device_str} "
                f"(1er run = téléchargement ~440 MB)…"
            )

            self._pipeline = pipeline(
                "text-classification",
                model=self.MODEL_NAME,
                device=device,
                top_k=None,         # Retourne tous les scores (pos/neg/neu)
                truncation=True,
                max_length=512,
            )
            self._available = True
            logger.info(f"[FinBERT] ✅ Modèle chargé sur {device_str}")

        except ImportError:
            logger.warning(
                "[FinBERT] transformers/torch non installés → FinBERT inactif\n"
                "  Installer : pip install transformers torch"
            )
        except Exception as e:
            logger.warning(f"[FinBERT] Erreur chargement: {e}")

    def is_available(self) -> bool:
        return self._available and self._pipeline is not None

    # ─── Prédiction ───────────────────────────────────────────────────────────

    def predict(self, news: List[dict]) -> Optional[dict]:
        """
        Analyse le sentiment financier d'une liste de news.

        FinBERT scores → direction trading :
          negative dominant → risk_off (crise / tension)
          positive dominant → risk_on  (bonne nouvelle économique)
          neutral dominant  → neutral

        Returns : {score, direction, event_type, reason, confidence, model, raw}
        """
        if not self.is_available():
            return None

        # Préparer les textes (top 20 par fiabilité, tronqués à 500 chars)
        texts: List[str] = []
        weights: List[float] = []
        for n in sorted(news, key=lambda x: -x.get("reliability", 0.25))[:20]:
            title = n.get("title", "").strip()
            desc  = n.get("description", "").strip()[:200]
            text  = f"{title}. {desc}".strip(" .")
            if len(text) > 15:
                texts.append(text[:500])
                weights.append(n.get("reliability", 0.25))

        if not texts:
            return None

        try:
            results = self._pipeline(texts)

            # Agréger les scores pondérés par fiabilité source
            total_pos = total_neg = total_neu = 0.0
            total_w = sum(weights)

            for res, w in zip(results, weights):
                scores = {r["label"].lower(): r["score"] for r in res}
                total_pos += scores.get("positive", 0.0) * w
                total_neg += scores.get("negative", 0.0) * w
                total_neu += scores.get("neutral",  0.0) * w

            if total_w > 0:
                pos = total_pos / total_w
                neg = total_neg / total_w
                neu = total_neu / total_w
            else:
                pos = neg = neu = 1 / 3

            # ── Mapping FinBERT → direction trading ──────────────────────────
            # FinBERT est entraîné sur du texte financier standard :
            # "negative" = mauvaise nouvelle économique → risk_off
            # "positive" = bonne nouvelle éco → risk_on
            # Note : FinBERT ne distingue pas geo / hawkish / dovish → on laisse
            # le type d'événement à "macro_*" (Phi-3 raffine ce point)
            if neg >= 0.40 and neg > pos:
                direction  = "risk_off"
                event_type = "macro_hawkish"
                score = min(0.35 + neg * 0.55, 0.95)
            elif pos >= 0.40 and pos > neg:
                direction  = "risk_on"
                event_type = "macro_dovish"
                score = min(0.35 + pos * 0.45, 0.90)
            else:
                direction  = "neutral"
                event_type = "none"
                score = max(0.10, 0.15 + neu * 0.20)

            confidence = max(pos, neg, neu)
            score = round(min(1.0, max(0.0, score)), 3)

            reason = (
                f"FinBERT {len(texts)} art.: "
                f"neg={neg:.0%} pos={pos:.0%} neu={neu:.0%}"
            )
            logger.info(
                f"[FinBERT] dir={direction} score={score:.2f} "
                f"conf={confidence:.2f} | {reason}"
            )

            return {
                "score":      score,
                "direction":  direction,
                "event_type": event_type,
                "reason":     reason,
                "confidence": round(confidence, 3),
                "model":      "finbert",
                "raw": {
                    "positive": round(pos, 3),
                    "negative": round(neg, 3),
                    "neutral":  round(neu, 3),
                },
            }

        except Exception as e:
            logger.error(f"[FinBERT] Erreur prédiction: {e}")
            return None
