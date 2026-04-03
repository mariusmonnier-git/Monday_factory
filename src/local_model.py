"""
🤖 LOCAL SENTIMENT MODEL — Monday Factory v2

Architecture légère (< 300 MB RAM) :
  Layer 1 : TF-IDF vectorizer  — ngram (1,3), max 8 000 features
  Layer 2 : SGDClassifier (log_loss) — 2 têtes : direction + event_type
  Layer 3 : Score calibration — mapping probabilité → score [0, 1]

  Optionnel : sentence-transformers/all-MiniLM-L6-v2 (~200 MB)
              Se substitue automatiquement au TF-IDF si installé.

Self-learning :
  • Bootstrap   : ~100 exemples synthétiques couvrant 8 types d'événements
  • Online      : partial_fit() depuis event_memory.json après chaque cycle
  • Labels      : P&L > 0 → direction correcte  |  P&L < 0 → direction inverse
  • Persistance : joblib (local_model.pkl) + stats JSON (local_model_stats.json)

Utilisation RAM estimée :
  TF-IDF seul             : ~25 MB
  + sentence-transformers : ~200 MB  (si disponible)
  Total max               : ~250 MB  (dans la limite 1 GB allouée)

Amélioration au fil du temps :
  Appelez model.update_from_outcomes(events) après chaque cycle de trading.
  Après ~20 cycles réels le modèle surpasse le filtre par mots-clés seul.
"""

import json
import logging
import os
import pickle
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np

logger = logging.getLogger("monday_factory.local_model")

# ─────────────────────────────────────────────────────────────────────────────
# Constantes
# ─────────────────────────────────────────────────────────────────────────────

DIRECTION_CLASSES  = ["neutral", "risk_off", "risk_on"]
EVENT_TYPE_CLASSES = [
    "boj_hawk", "geo", "geo_mideast",
    "macro_dovish", "macro_hawkish",
    "none", "opec_cut", "opec_hike",
]

# ─────────────────────────────────────────────────────────────────────────────
# Données de bootstrap synthétiques
# Chaque tuple : (texte, direction, event_type, score_cible)
# ─────────────────────────────────────────────────────────────────────────────
BOOTSTRAP_EXAMPLES: List[Tuple[str, str, str, float]] = [

    # ── GEO RISK-OFF ─────────────────────────────────────────────────────────
    ("Military strikes launched, war feared to escalate rapidly", "risk_off", "geo", 0.90),
    ("Russia invades neighboring country, NATO emergency meeting called", "risk_off", "geo", 0.93),
    ("Nuclear threat escalates, emergency UN Security Council convenes", "risk_off", "geo", 0.95),
    ("Terrorist attack kills dozens in European capital", "risk_off", "geo", 0.82),
    ("Country imposes military blockade, conflict imminent", "risk_off", "geo", 0.83),
    ("Assassination of foreign head of state sparks diplomatic crisis", "risk_off", "geo", 0.88),
    ("North Korea fires ballistic missile over Japan", "risk_off", "geo", 0.87),
    ("Coup attempt in major emerging market, government uncertain", "risk_off", "geo", 0.80),
    ("US conducts airstrikes, ground troops mobilized", "risk_off", "geo", 0.84),
    ("Cyber attack on power grid confirmed, state actor suspected", "risk_off", "geo", 0.76),
    ("La guerre éclate, les marchés s'effondrent", "risk_off", "geo", 0.88),
    ("Conflit militaire majeur, fuite vers les valeurs refuge", "risk_off", "geo", 0.86),
    ("Major earthquake destroys economic hub, infrastructure paralyzed", "risk_off", "geo", 0.72),
    ("Embassy bombed, diplomatic relations severed", "risk_off", "geo", 0.85),
    ("Civil unrest spreads across multiple cities, martial law declared", "risk_off", "geo", 0.78),

    # ── GEO MIDEAST ───────────────────────────────────────────────────────────
    ("Iran threatens to close Strait of Hormuz, oil prices spike", "risk_off", "geo_mideast", 0.90),
    ("Missile attack on oil tanker in Gulf, shipping routes disrupted", "risk_off", "geo_mideast", 0.87),
    ("Houthi rebels attack Saudi Aramco facility, output cut", "risk_off", "geo_mideast", 0.85),
    ("Israel conducts airstrikes in Gaza, escalation fears rise", "risk_off", "geo_mideast", 0.82),
    ("Iran nuclear facility hit, Middle East on edge", "risk_off", "geo_mideast", 0.88),
    ("Pipeline explosion in Iraq disrupts oil supply", "risk_off", "geo_mideast", 0.75),
    ("Saudi Arabia imposes embargo, energy markets shocked", "risk_off", "geo_mideast", 0.80),
    ("Tensions in Strait of Hormuz, tanker seized by Iranian forces", "risk_off", "geo_mideast", 0.83),
    ("Libya civil war resumes, oil exports halted", "risk_off", "geo_mideast", 0.78),
    ("Pétrole en tension après attaque sur infrastructure saoudienne", "risk_off", "geo_mideast", 0.82),

    # ── MACRO HAWKISH ─────────────────────────────────────────────────────────
    ("Federal Reserve unexpectedly hikes rates by 50 basis points", "risk_off", "macro_hawkish", 0.82),
    ("Fed Chair signals multiple rate hikes ahead, inflation too high", "risk_off", "macro_hawkish", 0.74),
    ("CPI comes in much hotter than expected, rate cut bets abandoned", "risk_off", "macro_hawkish", 0.77),
    ("ECB raises interest rates, hawkish statement surprises markets", "risk_off", "macro_hawkish", 0.72),
    ("US tariffs on Chinese goods announced, trade war escalates", "risk_off", "macro_hawkish", 0.73),
    ("NFP jobs data massively beats expectations, Fed on hold", "risk_off", "macro_hawkish", 0.66),
    ("Bank run at regional bank triggers systemic contagion fears", "risk_off", "macro_hawkish", 0.84),
    ("Sovereign debt downgrade shocks bond and currency markets", "risk_off", "macro_hawkish", 0.80),
    ("Major hedge fund collapses, counterparty risk feared", "risk_off", "macro_hawkish", 0.82),
    ("Flash crash triggers circuit breakers, liquidity evaporates", "risk_off", "macro_hawkish", 0.76),
    ("Currency crisis in emerging market threatens global contagion", "risk_off", "macro_hawkish", 0.81),
    ("La Fed relève ses taux de façon inattendue", "risk_off", "macro_hawkish", 0.78),
    ("Inflation en forte hausse, banque centrale contrainte d'agir", "risk_off", "macro_hawkish", 0.74),
    ("Crise bancaire, fuite vers les valeurs refuge", "risk_off", "macro_hawkish", 0.80),
    ("BOE raises rates sharply to combat stubborn inflation", "risk_off", "macro_hawkish", 0.68),

    # ── MACRO DOVISH ─────────────────────────────────────────────────────────
    ("Federal Reserve cuts interest rates by 50 basis points", "risk_on", "macro_dovish", 0.82),
    ("Fed signals pivot to easing, rate cuts expected next meeting", "risk_on", "macro_dovish", 0.76),
    ("ECB launches new QE stimulus program to support economy", "risk_on", "macro_dovish", 0.72),
    ("Jerome Powell hints at rate cuts, inflation under control", "risk_on", "macro_dovish", 0.74),
    ("Weak jobs report forces Fed to reconsider rate policy", "risk_on", "macro_dovish", 0.68),
    ("Emergency rate cut announced, recession fears mount", "risk_on", "macro_dovish", 0.80),
    ("Inflation falls to 2% target, central bank to ease", "risk_on", "macro_dovish", 0.66),
    ("Trade deal signed, tariffs removed, growth outlook improves", "risk_on", "macro_dovish", 0.65),
    ("G7 coordinates stimulus response, recession risk diminishing", "risk_on", "macro_dovish", 0.70),
    ("Fed balance sheet expansion announced, quantitative easing returns", "risk_on", "macro_dovish", 0.76),
    ("La BCE baisse ses taux, politique accommodante confirmée", "risk_on", "macro_dovish", 0.72),
    ("Inflation en baisse, la Fed va couper les taux bientôt", "risk_on", "macro_dovish", 0.68),
    ("Accord commercial signé, les droits de douane supprimés", "risk_on", "macro_dovish", 0.64),
    ("US-China trade talks progress, tariff reduction likely", "risk_on", "macro_dovish", 0.65),
    ("IMF upgrades global growth forecast, risk appetite returns", "risk_on", "macro_dovish", 0.60),

    # ── BOJ HAWK ─────────────────────────────────────────────────────────────
    ("Bank of Japan raises rates for first time in decades, yen surges", "risk_on", "boj_hawk", 0.87),
    ("BOJ signals imminent rate hike, yen strengthens sharply", "risk_on", "boj_hawk", 0.83),
    ("Japan inflation hits 30-year high, BOJ forced to act", "risk_on", "boj_hawk", 0.78),
    ("BOJ abandons yield curve control, markets shocked", "risk_on", "boj_hawk", 0.84),
    ("La BOJ relève ses taux pour la première fois depuis des années", "risk_on", "boj_hawk", 0.85),

    # ── OPEC CUT ─────────────────────────────────────────────────────────────
    ("OPEC announces surprise production cuts, oil prices jump sharply", "risk_off", "opec_cut", 0.82),
    ("Saudi Arabia unilaterally cuts oil output by 1 million barrels", "risk_off", "opec_cut", 0.80),
    ("OPEC+ extends production cuts, supply deficit to widen", "risk_off", "opec_cut", 0.76),
    ("Venezuela oil exports disrupted, OPEC output below quota", "risk_off", "opec_cut", 0.70),
    ("Réduction surprise de la production OPEP, pétrole en hausse", "risk_off", "opec_cut", 0.78),

    # ── OPEC HIKE ────────────────────────────────────────────────────────────
    ("OPEC increases production quotas, oil supply to surge", "risk_on", "opec_hike", 0.72),
    ("OPEC meeting ends with decision to pump more oil this quarter", "risk_on", "opec_hike", 0.68),
    ("Saudi Arabia to increase output, oil prices fall on supply glut", "risk_on", "opec_hike", 0.70),
    ("OPEP augmente sa production, baisse du pétrole attendue", "risk_on", "opec_hike", 0.68),

    # ── NEUTRAL / CALME ───────────────────────────────────────────────────────
    ("Markets quiet over the weekend, no major news catalyst", "neutral", "none", 0.10),
    ("Economic calendar light, low volatility expected this week", "neutral", "none", 0.12),
    ("Asian markets open slightly higher, no fresh catalyst", "neutral", "none", 0.15),
    ("Dollar steady as traders await Fed meeting next week", "neutral", "none", 0.18),
    ("European stocks mixed, no major directional move", "neutral", "none", 0.16),
    ("Forex majors range-bound, technical trading dominates", "neutral", "none", 0.14),
    ("Gold consolidates near support, awaiting catalyst", "neutral", "none", 0.13),
    ("Quiet weekend, light data ahead, no surprises expected", "neutral", "none", 0.10),
    ("Oil prices flat amid mixed demand signals from Asia", "neutral", "none", 0.16),
    ("Currencies stable in thin holiday trading conditions", "neutral", "none", 0.11),
    ("Calme sur les marchés ce weekend, aucune actualité majeure", "neutral", "none", 0.10),
    ("Les marchés forex sont stables, faible volatilité attendue", "neutral", "none", 0.12),
    ("Marchés asiatiques stables, pas de catalyseur en vue", "neutral", "none", 0.14),
    ("Semaine calme, agenda économique vide, aucun risque majeur", "neutral", "none", 0.11),
    ("Session asiatique tranquille, les positions restent stables", "neutral", "none", 0.13),
]


# ─────────────────────────────────────────────────────────────────────────────
# Modèle principal
# ─────────────────────────────────────────────────────────────────────────────

class LocalSentimentModel:
    """
    Modèle de sentiment local léger et auto-améliorant.

    Usage :
        model = LocalSentimentModel(model_dir=".")
        result = model.predict(news_list)  # news_list = sortie de fetch_news()
        # Après un cycle : mise à jour depuis la mémoire
        model.update_from_outcomes(event_memory.events)
    """

    MODEL_FILE = "local_model.pkl"
    STATS_FILE = "local_model_stats.json"

    def __init__(self, model_dir: str = "."):
        self.model_dir = Path(model_dir)
        self.model_path  = self.model_dir / self.MODEL_FILE
        self.stats_path  = self.model_dir / self.STATS_FILE

        # Encodeurs de labels (fixes)
        from sklearn.preprocessing import LabelEncoder
        self.dir_enc = LabelEncoder()
        self.dir_enc.fit(DIRECTION_CLASSES)
        self.evt_enc = LabelEncoder()
        self.evt_enc.fit(EVENT_TYPE_CLASSES)

        # Composants du modèle
        self.vectorizer   = None   # TF-IDF (fallback)
        self.dir_clf      = None   # Classifieur direction
        self.evt_clf      = None   # Classifieur event_type
        self.sentence_enc = None   # sentence-transformers (optionnel)
        self._use_st      = False  # True si sentence-transformers disponible

        # Statistiques
        self.stats: Dict = {
            "bootstrap_examples": 0,
            "real_examples": 0,
            "predictions": 0,
            "correct": 0,
            "last_retrain": None,
            "embedder": "tfidf",
        }

        self._try_load_sentence_transformer()
        self._load_or_bootstrap()

    # ─── Sentence-transformers (optionnel) ────────────────────────────────────

    def _try_load_sentence_transformer(self):
        try:
            from sentence_transformers import SentenceTransformer
            logger.info("[LocalModel] Chargement sentence-transformers (all-MiniLM-L6-v2)…")
            self.sentence_enc = SentenceTransformer("all-MiniLM-L6-v2")
            self._use_st = True
            self.stats["embedder"] = "sentence-transformers/all-MiniLM-L6-v2"
            logger.info("[LocalModel] ✅ sentence-transformers chargé (~200 MB RAM)")
        except Exception as e:
            logger.info(f"[LocalModel] sentence-transformers non disponible → TF-IDF ({e})")
            self._use_st = False
            self.stats["embedder"] = "tfidf"

    # ─── Vectorisation ────────────────────────────────────────────────────────

    def _vectorize(self, texts: List[str]) -> "np.ndarray":
        if self._use_st and self.sentence_enc:
            return self.sentence_enc.encode(
                texts, show_progress_bar=False, batch_size=32,
                normalize_embeddings=True,
            )
        if self.vectorizer is None:
            raise RuntimeError("Vectorizer non initialisé")
        return self.vectorizer.transform(texts).toarray()

    # ─── Chargement / Bootstrap ───────────────────────────────────────────────

    def _load_or_bootstrap(self):
        if self.model_path.exists():
            try:
                self._load()
                return
            except Exception as e:
                logger.warning(f"[LocalModel] Modèle corrompu, re-bootstrap ({e})")
        logger.info("[LocalModel] 🔄 Bootstrap initial sur données synthétiques…")
        self._bootstrap()

    def _load(self):
        data = pickle.loads(self.model_path.read_bytes())
        self.dir_clf    = data["dir_clf"]
        self.evt_clf    = data["evt_clf"]
        if not self._use_st:
            self.vectorizer = data.get("vectorizer")
        if self.stats_path.exists():
            with open(self.stats_path, encoding="utf-8") as f:
                self.stats = json.load(f)
        logger.info(
            f"[LocalModel] ✅ Modèle chargé — "
            f"{self.stats.get('bootstrap_examples', 0)} bootstrap + "
            f"{self.stats.get('real_examples', 0)} exemples réels"
        )

    def _bootstrap(self):
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import SGDClassifier

        texts      = [ex[0] for ex in BOOTSTRAP_EXAMPLES]
        dir_labels = self.dir_enc.transform([ex[1] for ex in BOOTSTRAP_EXAMPLES])
        evt_labels = self.evt_enc.transform([ex[2] for ex in BOOTSTRAP_EXAMPLES])

        # Vectoriser
        if not self._use_st:
            self.vectorizer = TfidfVectorizer(
                ngram_range=(1, 3), max_features=8_000,
                sublinear_tf=True, min_df=1,
            )
            self.vectorizer.fit(texts)

        X = self._vectorize(texts)

        # Direction
        self.dir_clf = SGDClassifier(
            loss="log_loss", alpha=0.001, max_iter=2_000,
            random_state=42, class_weight="balanced",
        )
        self.dir_clf.fit(X, dir_labels)

        # Event type
        self.evt_clf = SGDClassifier(
            loss="log_loss", alpha=0.001, max_iter=2_000,
            random_state=42, class_weight="balanced",
        )
        self.evt_clf.fit(X, evt_labels)

        self.stats["bootstrap_examples"] = len(texts)
        self._save()
        logger.info(f"[LocalModel] ✅ Bootstrap terminé — {len(texts)} exemples")

    # ─── Prédiction ───────────────────────────────────────────────────────────

    def predict(self, news: List[dict]) -> dict:
        """
        Prédit direction, event_type et score depuis une liste de news.
        Les news sont pondérées par leur fiabilité (reliability).

        Returns :
            {score, direction, event_type, reason, confidence, model: "local"}
        """
        if not news:
            return self._empty_result("Aucune news fournie")

        # Construire le corpus pondéré par fiabilité
        corpus: List[str] = []
        for n in sorted(news, key=lambda x: -x.get("reliability", 0.25))[:40]:
            text = (n.get("title", "") + " " + n.get("description", "")).strip()
            if not text:
                continue
            # Tier1 (1.0) → 4 répétitions ; Tier4 (0.25) → 1 répétition
            weight = n.get("reliability", 0.25)
            repeats = max(1, round(weight * 4))
            corpus.extend([text] * repeats)

        if not corpus:
            return self._empty_result("Texte vide après filtrage")

        # Vectoriser et moyenner
        X = self._vectorize(corpus)
        X_mean = X.mean(axis=0, keepdims=True)

        # Direction
        dir_proba = self.dir_clf.predict_proba(X_mean)[0]
        dir_idx   = int(dir_proba.argmax())
        direction = self.dir_enc.inverse_transform([dir_idx])[0]
        dir_conf  = float(dir_proba[dir_idx])

        # Event type
        evt_proba = self.evt_clf.predict_proba(X_mean)[0]
        evt_idx   = int(evt_proba.argmax())
        event_type = self.evt_enc.inverse_transform([evt_idx])[0]
        evt_conf   = float(evt_proba[evt_idx])

        # Score calibré
        score = self._compute_score(direction, event_type, dir_conf)

        # Raison (titres les plus fiables)
        top_news = sorted(news, key=lambda x: -x.get("reliability", 0.25))[:2]
        reason = " | ".join(n.get("title", "")[:80] for n in top_news if n.get("title"))

        self.stats["predictions"] += 1
        self._save_stats()

        result = {
            "score":      round(score, 3),
            "direction":  direction,
            "event_type": event_type,
            "reason":     reason,
            "confidence": round((dir_conf + evt_conf) / 2, 3),
            "model":      "local",
        }
        logger.info(
            f"[LocalModel] dir={direction}({dir_conf:.0%}) "
            f"evt={event_type}({evt_conf:.0%}) score={score:.2f}"
        )
        return result

    def _compute_score(self, direction: str, event_type: str, dir_conf: float) -> float:
        """Mappe les probabilités en score de risque [0, 1]."""
        if direction == "neutral":
            return max(0.10, 0.20 * (1 - dir_conf))

        base_scores = {
            "geo":           0.60,
            "geo_mideast":   0.58,
            "boj_hawk":      0.55,
            "macro_hawkish": 0.48,
            "macro_dovish":  0.48,
            "opec_cut":      0.50,
            "opec_hike":     0.48,
            "none":          0.32,
        }
        base = base_scores.get(event_type, 0.35)
        score = base + dir_conf * (1 - base) * 0.65
        return min(1.0, max(0.0, score))

    def _empty_result(self, reason: str) -> dict:
        return {
            "score": 0.15, "direction": "neutral",
            "event_type": "none", "reason": reason,
            "confidence": 0.10, "model": "local",
        }

    # ─── Self-learning ────────────────────────────────────────────────────────

    def update_from_outcomes(self, events: List[dict]):
        """
        Met à jour le modèle depuis les événements avec outcome connu.

        Chaque event doit contenir :
            description  : texte décrivant l'événement (utilisé comme feature)
            direction    : direction prédite à l'époque
            event_type   : type d'événement prédit
            total_pnl    : P&L réalisé (> 0 = correct pour un trade SENTINEL)
            ia_correct   : bool ou None (override manuel)
            mode         : "SENTINEL" | "MR" | "SKIP"
        """
        labeled: List[Tuple[str, str, str]] = []

        for ev in events:
            text = ev.get("description", "").strip()
            if not text:
                continue

            # Dériver le label
            if ev.get("ia_correct") is not None:
                correct = bool(ev["ia_correct"])
            elif ev.get("total_pnl") is not None and ev.get("mode") == "SENTINEL":
                correct = float(ev["total_pnl"]) > 0
            else:
                continue  # Pas d'outcome connu → ignorer

            direction  = ev.get("direction", "neutral")
            event_type = ev.get("event_type", "none")

            # Si direction incorrecte → inverser pour apprendre la vraie direction
            if not correct and direction in ("risk_off", "risk_on"):
                direction = "risk_on" if direction == "risk_off" else "risk_off"

            if direction  not in DIRECTION_CLASSES:  direction  = "neutral"
            if event_type not in EVENT_TYPE_CLASSES: event_type = "none"

            labeled.append((text, direction, event_type))

        if not labeled:
            logger.info("[LocalModel] Aucun exemple labelé disponible pour mise à jour")
            return

        logger.info(f"[LocalModel] 📈 Mise à jour incrémentale — {len(labeled)} exemples réels")

        texts      = [ex[0] for ex in labeled]
        dir_labels = self.dir_enc.transform([ex[1] for ex in labeled])
        evt_labels = self.evt_enc.transform([ex[2] for ex in labeled])

        # Reconstruire le vocab TF-IDF si besoin (ne pas perdre les termes bootstrap)
        if not self._use_st and self.vectorizer:
            all_texts = texts + [ex[0] for ex in BOOTSTRAP_EXAMPLES]
            self.vectorizer.fit(all_texts)

        X = self._vectorize(texts)

        # partial_fit → apprentissage incrémental sans repartir de zéro
        self.dir_clf.partial_fit(
            X, dir_labels,
            classes=np.arange(len(DIRECTION_CLASSES)),
        )
        self.evt_clf.partial_fit(
            X, evt_labels,
            classes=np.arange(len(EVENT_TYPE_CLASSES)),
        )

        self.stats["real_examples"]  += len(labeled)
        self.stats["last_retrain"]    = datetime.utcnow().isoformat()
        self._save()
        logger.info(
            f"[LocalModel] ✅ Modèle mis à jour — "
            f"total réel: {self.stats['real_examples']}"
        )

    def update_from_csv(self, csv_path: str, min_rows: int = 5):
        """
        Met à jour le modèle depuis l'historique CSV (ia_events.csv).
        Alternative à update_from_outcomes() qui lit directement le CSV history.

        Args:
            csv_path : chemin vers ia_events.csv (ou répertoire contenant ce fichier)
            min_rows : nombre minimum de lignes labélisées requis
        """
        from pathlib import Path
        p = Path(csv_path)
        if p.is_dir():
            p = p / "history" / "ia_events.csv"
        if not p.exists():
            logger.info(f"[LocalModel] CSV absent: {p}")
            return

        try:
            from src.csv_history import CSVHistory
            from src import config as bot_config
            csv_cfg = getattr(bot_config, "CSV_HISTORY", {"data_dir": "history"})
            h = CSVHistory(csv_cfg)
            training_data = h.get_training_data(min_rows=min_rows)
            if training_data:
                self.update_from_outcomes(training_data)
                logger.info(
                    f"[LocalModel] update_from_csv — "
                    f"{len(training_data)} exemples depuis {p.name}"
                )
            else:
                logger.info(
                    f"[LocalModel] Pas assez de données labélisées dans {p.name} "
                    f"(min={min_rows})"
                )
        except Exception as e:
            logger.warning(f"[LocalModel] update_from_csv échoué: {e}")

    def record_outcome(self, prediction_score: float, was_correct: bool):
        """Enregistre un résultat de prédiction pour suivre la précision."""
        self.stats["predictions"] = self.stats.get("predictions", 0) + 1
        if was_correct:
            self.stats["correct"] = self.stats.get("correct", 0) + 1
        self._save_stats()

    # ─── Persistance ─────────────────────────────────────────────────────────

    def _save(self):
        self.model_dir.mkdir(parents=True, exist_ok=True)
        data = {"dir_clf": self.dir_clf, "evt_clf": self.evt_clf}
        if not self._use_st:
            data["vectorizer"] = self.vectorizer
        self.model_path.write_bytes(pickle.dumps(data))
        self._save_stats()

    def _save_stats(self):
        self.model_dir.mkdir(parents=True, exist_ok=True)
        with open(self.stats_path, "w", encoding="utf-8") as f:
            json.dump(self.stats, f, indent=2)

    def get_stats(self) -> dict:
        """Retourne les statistiques du modèle."""
        preds = self.stats.get("predictions", 0)
        correct = self.stats.get("correct", 0)
        return {
            **self.stats,
            "accuracy": round(correct / preds, 3) if preds > 0 else 0.0,
        }

    def __repr__(self) -> str:
        s = self.get_stats()
        return (
            f"<LocalSentimentModel embedder={s['embedder']} "
            f"bootstrap={s['bootstrap_examples']} real={s['real_examples']} "
            f"accuracy={s['accuracy']:.0%}>"
        )
