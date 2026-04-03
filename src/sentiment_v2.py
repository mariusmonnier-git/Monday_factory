"""
🏭 MONDAY FACTORY v2 — Filtre IA Sentiment
Triple couche: Multi-modèle + Fiabilité sources + Confirmation prix Hyperliquid
"""

import os
import json
import time
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import requests

logger = logging.getLogger("monday_factory.sentiment")


class SentimentAnalyzerV2:
    """
    Filtre IA v2 — 4 voters : Claude + GPT + Local Model + Keywords.

    Pipeline:
    1. Collecter les news (NewsAPI + Finnhub)
    2. Pondérer par fiabilité de la source (Tier 1-4)
    3. Vote multi-modèle (Claude + GPT + Local + Keywords)
       → Fonctionne MÊME sans clés API grâce au local model
    4. Vérifier confirmation par le prix Hyperliquid
    5. Produire score final + direction + conviction

    Self-learning :
       Le local model s'améliore après chaque cycle via update_from_outcomes().
       Appeler get_local_model() pour y accéder depuis main.py.
    """

    def __init__(self, config: dict, exchange=None):
        self.cfg          = config
        self.exchange     = exchange
        self.anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
        self.openai_key    = os.getenv("OPENAI_API_KEY",    "")
        self.newsapi_key   = os.getenv("NEWSAPI_KEY",       "")
        self.finnhub_key   = os.getenv("FINNHUB_KEY",       "")

        from src import config as bot_config

        # ── Modèle local TF-IDF + SGD ─────────────────────────────────────────
        self._local_model = None
        if config.get("models", {}).get("local", {}).get("enabled", False):
            try:
                from src.local_model import LocalSentimentModel
                model_dir = bot_config.LOCAL_MODEL.get("model_dir", ".")
                self._local_model = LocalSentimentModel(model_dir=model_dir)
                logger.info(f"🤖 Local model initialisé: {self._local_model}")
            except Exception as e:
                logger.warning(f"Local model non disponible: {e}")

        # ── FinBERT (sentiment financier ~440 MB) ─────────────────────────────
        self._finbert_model = None
        if config.get("models", {}).get("finbert", {}).get("enabled", False):
            try:
                from src.finbert_model import FinBERTModel
                self._finbert_model = FinBERTModel(
                    bot_config.FINBERT_MODEL
                )
                if self._finbert_model.is_available():
                    logger.info("🏦 FinBERT initialisé")
                else:
                    logger.warning("FinBERT chargé mais non disponible")
            except Exception as e:
                logger.warning(f"FinBERT non disponible: {e}")

        # ── Phi-3-mini Q4 (LLM local ~2.5 GB) ────────────────────────────────
        self._phi3_model = None
        if config.get("models", {}).get("phi3", {}).get("enabled", False):
            try:
                from src.phi3_model import Phi3Model
                self._phi3_model = Phi3Model(bot_config.PHI3_MODEL)
                if self._phi3_model.is_available():
                    logger.info("🧠 Phi-3-mini-Q4 initialisé")
                else:
                    logger.info(
                        "Phi-3 non disponible (GGUF absent ou llama-cpp manquant)"
                    )
            except Exception as e:
                logger.warning(f"Phi-3 non disponible: {e}")

        # ── Historique CSV ────────────────────────────────────────────────────
        self._csv_history = None
        csv_cfg = getattr(bot_config, "CSV_HISTORY", {})
        if csv_cfg.get("enabled", False):
            try:
                from src.csv_history import CSVHistory
                self._csv_history = CSVHistory(csv_cfg)
                logger.info("📊 CSV History initialisé")
            except Exception as e:
                logger.warning(f"CSV History non disponible: {e}")

    def get_local_model(self):
        """Accès au local model depuis main.py pour le retraining."""
        return self._local_model

    def get_csv_history(self):
        """Accès au CSV history depuis main.py pour les trades + outcomes."""
        return self._csv_history

    # =================================================================
    # ÉTAPE 1 — COLLECTE NEWS
    # =================================================================

    def fetch_news(self) -> List[dict]:
        """Collecte les news de toutes les sources."""
        all_news = []
        all_news.extend(self._fetch_newsapi())
        all_news.extend(self._fetch_finnhub())

        # Dédupliquer
        seen = set()
        unique = []
        for n in all_news:
            key = n["title"][:50].lower()
            if key not in seen:
                seen.add(key)
                unique.append(n)

        logger.info(f"📰 {len(unique)} news uniques collectées")
        return unique

    def _fetch_newsapi(self) -> List[dict]:
        if not self.newsapi_key:
            return []
        try:
            since = datetime.utcnow() - timedelta(hours=self.cfg.get("lookback_hours", 48))
            resp = requests.get("https://newsapi.org/v2/everything", params={
                "q": "forex OR gold OR oil OR OPEC OR Fed OR ECB OR war OR sanctions OR tariff",
                "from": since.strftime("%Y-%m-%dT%H:%M:%S"),
                "language": "en", "sortBy": "relevancy", "pageSize": 30,
                "apiKey": self.newsapi_key,
            }, timeout=15)
            resp.raise_for_status()
            return [{"title": a["title"], "description": a.get("description", ""),
                     "source": a.get("source", {}).get("name", ""), "url": a.get("url", ""),
                     "published": a.get("publishedAt", "")} for a in resp.json().get("articles", []) if a.get("title")]
        except Exception as e:
            logger.error(f"NewsAPI erreur: {e}")
            return []

    def _fetch_finnhub(self) -> List[dict]:
        if not self.finnhub_key:
            return []
        try:
            resp = requests.get("https://finnhub.io/api/v1/news", params={
                "category": "general", "token": self.finnhub_key}, timeout=15)
            resp.raise_for_status()
            since = datetime.utcnow() - timedelta(hours=self.cfg.get("lookback_hours", 48))
            return [{"title": a.get("headline", ""), "description": a.get("summary", ""),
                     "source": a.get("source", ""), "url": a.get("url", ""),
                     "published": datetime.fromtimestamp(a.get("datetime", 0)).isoformat()}
                    for a in resp.json() if datetime.fromtimestamp(a.get("datetime", 0)) >= since]
        except Exception as e:
            logger.error(f"Finnhub erreur: {e}")
            return []

    # =================================================================
    # ÉTAPE 2 — PONDÉRATION PAR FIABILITÉ DE SOURCE
    # =================================================================

    def weight_by_source(self, news: List[dict]) -> List[dict]:
        """Ajoute un poids de fiabilité à chaque news selon sa source."""
        reliability = self.cfg.get("source_reliability", {})

        for n in news:
            raw_source = n.get("source", "")
            if isinstance(raw_source, dict):
                raw_source = raw_source.get("name", "")
            source_lower = (str(raw_source) + " " + n.get("url", "")).lower()
            n["reliability"] = 0.25  # Tier 4 par défaut

            for tier_name in ["tier1", "tier2", "tier3"]:
                tier = reliability.get(tier_name, {})
                for kw in tier.get("keywords", []):
                    if kw.lower() in source_lower:
                        n["reliability"] = tier["weight"]
                        n["tier"] = tier_name
                        break
                if n["reliability"] > 0.25:
                    break

        # Log les sources Tier 1
        tier1 = [n for n in news if n.get("tier") == "tier1"]
        if tier1:
            logger.info(f"🏛️ {len(tier1)} sources Tier 1 (Reuters/Bloomberg/officiel)")
        return news

    # =================================================================
    # ÉTAPE 3 — VOTE MULTI-MODÈLE
    # =================================================================

    def analyze_multi_model(self, news: List[dict]) -> dict:
        """
        3 modèles votent indépendamment. Vote pondéré.
        Retourne: {score, direction, event_type, conviction, votes}
        """
        models_cfg = self.cfg.get("models", {})
        votes = []

        # --- Vote 1: Claude ---
        if models_cfg.get("claude", {}).get("enabled") and self.anthropic_key:
            claude_result = self._ask_claude(news)
            if claude_result:
                claude_result["weight"] = models_cfg["claude"]["weight"]
                claude_result["model"] = "claude"
                votes.append(claude_result)
                logger.info(f"  🟣 Claude: score={claude_result['score']:.2f} dir={claude_result.get('direction','?')} type={claude_result.get('event_type','?')}")

        # --- Vote 2: GPT ---
        if models_cfg.get("gpt", {}).get("enabled") and self.openai_key:
            gpt_result = self._ask_gpt(news)
            if gpt_result:
                gpt_result["weight"] = models_cfg["gpt"]["weight"]
                gpt_result["model"] = "gpt"
                votes.append(gpt_result)
                logger.info(f"  🟢 GPT: score={gpt_result['score']:.2f} dir={gpt_result.get('direction','?')} type={gpt_result.get('event_type','?')}")

        # --- Vote 3: FinBERT (sentiment financier) ---
        if (models_cfg.get("finbert", {}).get("enabled")
                and self._finbert_model
                and self._finbert_model.is_available()):
            fb_result = self._finbert_model.predict(news)
            if fb_result:
                fb_result["weight"] = models_cfg["finbert"]["weight"]
                votes.append(fb_result)
                logger.info(
                    f"  🏦 FinBERT: score={fb_result['score']:.2f} "
                    f"dir={fb_result.get('direction','?')} "
                    f"type={fb_result.get('event_type','?')}"
                )

        # --- Vote 4: Phi-3-mini (raisonnement géopolitique) ---
        if (models_cfg.get("phi3", {}).get("enabled")
                and self._phi3_model
                and self._phi3_model.is_available()):
            phi_result = self._phi3_model.predict(news)
            if phi_result:
                phi_result["weight"] = models_cfg["phi3"]["weight"]
                votes.append(phi_result)
                logger.info(
                    f"  🧠 Phi-3: score={phi_result['score']:.2f} "
                    f"dir={phi_result.get('direction','?')} "
                    f"type={phi_result.get('event_type','?')}"
                )

        # --- Vote 5: Local Model (TF-IDF + SGD) ---
        if models_cfg.get("local", {}).get("enabled") and self._local_model:
            local_result = self._ask_local_model(news)
            if local_result:
                local_result["weight"] = models_cfg["local"]["weight"]
                local_result["model"]  = "local"
                votes.append(local_result)
                logger.info(
                    f"  🤖 LocalModel: score={local_result['score']:.2f} "
                    f"dir={local_result.get('direction','?')} "
                    f"type={local_result.get('event_type','?')}"
                )

        # --- Vote 6: Keywords (déterministe) ---
        if models_cfg.get("keywords", {}).get("enabled"):
            kw_result = self._analyze_keywords(news)
            kw_result["weight"] = models_cfg["keywords"]["weight"]
            kw_result["model"] = "keywords"
            votes.append(kw_result)
            logger.info(
                f"  🔵 Keywords: score={kw_result['score']:.2f} "
                f"dir={kw_result.get('direction','?')} "
                f"type={kw_result.get('event_type','?')}"
            )

        if not votes:
            logger.warning("Aucun modèle n'a voté — fallback NOISE")
            return {"score": 0.15, "direction": "neutral", "event_type": "none",
                    "conviction": 0.0, "votes": [], "consensus": False}

        # --- Vote pondéré ---
        total_weight = sum(v["weight"] for v in votes)
        weighted_score = sum(v["score"] * v["weight"] for v in votes) / total_weight

        # Direction: vote majoritaire pondéré
        dir_votes = {}
        for v in votes:
            d = v.get("direction", "neutral")
            dir_votes[d] = dir_votes.get(d, 0) + v["weight"]
        direction = max(dir_votes, key=dir_votes.get) if dir_votes else "neutral"

        # Event type: majorité simple
        type_votes = {}
        for v in votes:
            t = v.get("event_type", "none")
            type_votes[t] = type_votes.get(t, 0) + 1
        event_type = max(type_votes, key=type_votes.get) if type_votes else "none"

        # Consensus: les modèles sont-ils d'accord?
        directions = [v.get("direction", "neutral") for v in votes]
        consensus = len(set(directions)) == 1  # Unanime

        # Conviction: combinaison du score et du consensus
        conviction = weighted_score * (1.2 if consensus else 0.8)
        conviction = min(conviction, 1.0)

        result = {
            "score": round(weighted_score, 3),
            "direction": direction,
            "event_type": event_type,
            "conviction": round(conviction, 3),
            "consensus": consensus,
            "votes": votes,
        }

        logger.info(f"📊 Vote final: score={result['score']:.2f} dir={direction} "
                    f"type={event_type} consensus={'OUI' if consensus else 'NON'} "
                    f"conviction={conviction:.2f}")

        # Enregistrer dans l'historique CSV (si activé)
        if self._csv_history and news:
            try:
                self._csv_history.record_ia_event(news, votes, result)
            except Exception as e:
                logger.warning(f"CSV History record_ia_event échoué: {e}")

        return result

    def _ask_claude(self, news: List[dict]) -> Optional[dict]:
        """Demande à Claude d'analyser les news."""
        news_text = "\n".join(
            f"[{n.get('source','')}|fiab={n.get('reliability',0.25):.0%}] {n['title']}"
            for n in sorted(news, key=lambda x: -x.get("reliability", 0))[:20]
        )

        prompt = f"""Tu es analyste risque senior chez JP Morgan. Analyse ces news du weekend pour le trading forex/commodités lundi.

NEWS (triées par fiabilité source):
{news_text}

Réponds UNIQUEMENT en JSON:
{{
  "score": 0.XX,        // 0.0=calme total, 0.5=modéré, 0.8=crise, 1.0=guerre mondiale
  "direction": "...",    // "risk_off" (crise→or/yen montent) ou "risk_on" (bonne nouvelle) ou "neutral"
  "event_type": "...",   // "geo" / "macro_hawkish" / "macro_dovish" / "opec_cut" / "opec_hike" / "boj_hawk" / "geo_mideast" / "none"
  "reason": "..."        // 1 ligne
}}"""

        try:
            resp = requests.post("https://api.anthropic.com/v1/messages",
                headers={"x-api-key": self.anthropic_key, "anthropic-version": "2023-06-01",
                         "content-type": "application/json"},
                json={"model": self.cfg["models"]["claude"]["model"],
                      "max_tokens": 500, "messages": [{"role": "user", "content": prompt}]},
                timeout=30)
            resp.raise_for_status()
            content = resp.json()["content"][0]["text"].strip()
            if content.startswith("```"): content = content.split("\n", 1)[1]
            if content.endswith("```"): content = content.rsplit("```", 1)[0]
            return json.loads(content.strip())
        except Exception as e:
            logger.error(f"Claude erreur: {e}")
            return None

    def _ask_gpt(self, news: List[dict]) -> Optional[dict]:
        """Demande à GPT d'analyser les news."""
        news_text = "\n".join(
            f"[{n.get('source','')}] {n['title']}"
            for n in sorted(news, key=lambda x: -x.get("reliability", 0))[:20]
        )

        prompt = f"""Analyze these weekend news for Monday forex/commodity trading risk.

NEWS:
{news_text}

Reply ONLY in JSON:
{{
  "score": 0.XX,        // 0.0=calm, 0.5=moderate, 0.8=crisis, 1.0=extreme
  "direction": "...",    // "risk_off" or "risk_on" or "neutral"
  "event_type": "...",   // "geo" / "macro_hawkish" / "macro_dovish" / "opec_cut" / "opec_hike" / "boj_hawk" / "geo_mideast" / "none"
  "reason": "..."
}}"""

        try:
            resp = requests.post("https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {self.openai_key}", "Content-Type": "application/json"},
                json={"model": self.cfg["models"]["gpt"]["model"],
                      "messages": [{"role": "user", "content": prompt}],
                      "max_tokens": 500, "temperature": 0.3},
                timeout=30)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"].strip()
            if content.startswith("```"): content = content.split("\n", 1)[1]
            if content.endswith("```"): content = content.rsplit("```", 1)[0]
            return json.loads(content.strip())
        except Exception as e:
            logger.error(f"GPT erreur: {e}")
            return None

    def _ask_local_model(self, news: List[dict]) -> Optional[dict]:
        """Voter local — TF-IDF + SGD (fonctionne sans clés API)."""
        if not self._local_model:
            return None
        try:
            return self._local_model.predict(news)
        except Exception as e:
            logger.error(f"Local model erreur: {e}")
            return None

    def _analyze_keywords(self, news: List[dict]) -> dict:
        """Analyse par mots-clés pondérée par fiabilité source."""
        geo_kw = self.cfg.get("keywords_geo", [])
        hawkish_kw = self.cfg.get("keywords_macro_hawkish", [
            "rate hike", "tightening", "hawkish", "inflation surge",
            "CPI surprise", "NFP shock", "tariff", "trade war",
            "default", "downgrade", "bank run",
        ])
        dovish_kw = self.cfg.get("keywords_macro_dovish", [
            "rate cut", "easing", "dovish", "QE", "stimulus",
            "emergency cut", "recession", "depression",
            "rate cut expectations", "pivot",
        ])
        # keywords_macro reste pour rétrocompatibilité (traité comme hawkish)
        macro_legacy_kw = self.cfg.get("keywords_macro", [])

        geo_score = 0.0
        hawkish_score = 0.0
        dovish_score = 0.0
        total_weight = 0.0

        for n in news:
            text = (n.get("title", "") + " " + n.get("description", "")).lower()
            reliability = n.get("reliability", 0.25)

            article_matched_geo  = False
            article_matched_hawk = False
            article_matched_dove = False

            for kw in geo_kw:
                if kw.lower() in text:
                    geo_score += reliability
                    article_matched_geo = True
                    break
            for kw in hawkish_kw:
                if kw.lower() in text:
                    hawkish_score += reliability
                    article_matched_hawk = True
                    break
            for kw in dovish_kw:
                if kw.lower() in text:
                    dovish_score += reliability
                    article_matched_dove = True
                    break

            # Fallback legacy par article (pas global) :
            # Si aucun mot spécifique hawkish/dovish/geo n'a matché sur cet article,
            # essayer les keywords_macro génériques (OPEC, BOJ, Fed, etc.)
            if not article_matched_hawk and not article_matched_dove and not article_matched_geo:
                for kw in macro_legacy_kw:
                    if kw.lower() in text:
                        hawkish_score += reliability * 0.5  # ambigu → poids 50%
                        break

            total_weight += reliability

        if total_weight == 0:
            return {"score": 0.1, "direction": "neutral", "event_type": "none"}

        geo_pct = geo_score / total_weight
        hawk_pct = hawkish_score / total_weight
        dove_pct = dovish_score / total_weight

        if geo_pct >= 0.20:
            return {"score": min(0.5 + geo_pct, 0.95), "direction": "risk_off", "event_type": "geo"}
        elif hawk_pct >= 0.20 and hawk_pct >= dove_pct:
            return {"score": min(0.4 + hawk_pct, 0.85), "direction": "risk_off", "event_type": "macro_hawkish"}
        elif dove_pct >= 0.20 and dove_pct > hawk_pct:
            return {"score": min(0.4 + dove_pct, 0.85), "direction": "risk_on", "event_type": "macro_dovish"}
        elif geo_pct > 0.08 or hawk_pct > 0.08 or dove_pct > 0.08:
            return {"score": 0.35, "direction": "neutral", "event_type": "none"}
        else:
            return {"score": 0.15, "direction": "neutral", "event_type": "none"}

    # =================================================================
    # ÉTAPE 4 — CONFIRMATION PAR LE PRIX HYPERLIQUID
    # =================================================================

    def check_price_confirmation(self, ia_result: dict) -> dict:
        """
        Vérifie si le prix sur Hyperliquid confirme le signal IA.
        Ajuste le score en conséquence.
        """
        if not self.exchange:
            logger.warning("Pas de connecteur exchange — skip confirmation prix")
            return ia_result

        pc_cfg = self.cfg.get("price_confirmation", {})
        if not pc_cfg.get("enabled"):
            return ia_result

        direction = ia_result.get("direction", "neutral")
        if direction == "neutral":
            return ia_result

        logger.info("🔍 Vérification confirmation prix Hyperliquid...")

        confirmations = 0
        divergences = 0
        details = []

        # Vérifier chaque instrument clé
        check_pairs = {
            "GOLD": {"expected": "up" if direction == "risk_off" else "down"},
            "JPY/USDC": {"expected": "up" if direction == "risk_off" else "down"},
        }

        for pair, expected in check_pairs.items():
            try:
                current = self.exchange.get_price(pair)
                # Comparer avec le prix d'il y a quelques heures
                historical = self.exchange.get_price_hours_ago(pair, hours=4)
                volume = self.exchange.get_recent_volume(pair, hours=4)
                normal_volume = self.exchange.get_average_weekend_volume(pair)

                if current is None or historical is None:
                    continue

                move_pct = (current - historical) / historical * 100
                min_move = pc_cfg.get("min_move_pct", 0.15)
                vol_mult = volume / max(normal_volume, 1) if normal_volume else 1

                moved_enough = abs(move_pct) > min_move
                volume_confirms = vol_mult >= pc_cfg.get("min_volume_mult", 3.0)
                direction_matches = (
                    (expected["expected"] == "up" and move_pct > 0) or
                    (expected["expected"] == "down" and move_pct < 0)
                )

                if moved_enough and direction_matches and volume_confirms:
                    confirmations += 1
                    details.append(f"✅ {pair}: {move_pct:+.2f}% vol={vol_mult:.1f}x → CONFIRME")
                elif moved_enough and not direction_matches:
                    divergences += 1
                    details.append(f"❌ {pair}: {move_pct:+.2f}% → DIVERGE")
                else:
                    details.append(f"⏸️ {pair}: {move_pct:+.2f}% vol={vol_mult:.1f}x → PAS ASSEZ")

            except Exception as e:
                logger.error(f"Erreur vérification prix {pair}: {e}")

        for d in details:
            logger.info(f"  {d}")

        # Ajuster le score
        adjusted_score = ia_result["score"]
        if confirmations > 0 and divergences == 0:
            adjusted_score += pc_cfg.get("weight_boost", 0.15)
            ia_result["price_confirmed"] = True
            logger.info(f"📈 Prix CONFIRME → score ajusté {ia_result['score']:.2f} → {adjusted_score:.2f}")
        elif divergences > 0:
            adjusted_score += pc_cfg.get("weight_penalty", -0.20)
            ia_result["price_confirmed"] = False
            logger.info(f"📉 Prix DIVERGE → score ajusté {ia_result['score']:.2f} → {adjusted_score:.2f}")
        else:
            ia_result["price_confirmed"] = None
            logger.info(f"⏸️ Prix NEUTRE → score inchangé")

        ia_result["score"] = max(0, min(1, round(adjusted_score, 3)))
        ia_result["price_details"] = details
        return ia_result

    # =================================================================
    # PIPELINE COMPLET
    # =================================================================

    def run(self) -> dict:
        """
        Pipeline complet:
        1. Collecter news
        2. Pondérer sources
        3. Vote multi-modèle
        4. Confirmation prix
        5. Décision finale
        """
        logger.info("")
        logger.info("=" * 60)
        logger.info("🧠 FILTRE IA v2 — Pipeline complet")
        logger.info("=" * 60)

        # 1. News
        news = self.fetch_news()
        if not news:
            logger.warning("Aucune news → mode CALME par défaut")
            return self._default_calm()

        # 2. Fiabilité sources
        news = self.weight_by_source(news)

        # 3. Vote multi-modèle
        ia_result = self.analyze_multi_model(news)

        # 4. Confirmation prix
        ia_result = self.check_price_confirmation(ia_result)

        # 5. Décision finale
        thresholds = self.cfg.get("thresholds", {})
        score = ia_result["score"]

        if score >= thresholds.get("sentinel_min", 0.70):
            ia_result["mode"] = "SENTINEL"
            ia_result["extreme"] = score >= thresholds.get("extreme", 0.85)
        elif score <= thresholds.get("mr_max", 0.45):
            ia_result["mode"] = "MR"
            ia_result["extreme"] = False
        else:
            ia_result["mode"] = "SKIP"
            ia_result["extreme"] = False

        mode_emoji = {"SENTINEL": "🔴", "MR": "🟢", "SKIP": "⚪"}
        logger.info(f"\n{mode_emoji.get(ia_result['mode'], '?')} DÉCISION FINALE: {ia_result['mode']}")
        logger.info(f"  Score: {score:.2f} | Direction: {ia_result.get('direction')} | "
                    f"Conviction: {ia_result.get('conviction', 0):.2f} | "
                    f"Consensus: {'OUI' if ia_result.get('consensus') else 'NON'} | "
                    f"Prix confirme: {ia_result.get('price_confirmed')}")
        logger.info("=" * 60)

        return ia_result

    def run_with_news(self, news: List[dict]) -> dict:
        """
        Version de run() qui bypasse la collecte de news et utilise la liste fournie.
        Utile pour les tests (fake news) et le backtesting.
        """
        if not news:
            return self._default_calm()

        news = self.weight_by_source(news)
        ia_result = self.analyze_multi_model(news)
        ia_result = self.check_price_confirmation(ia_result)

        thresholds = self.cfg.get("thresholds", {})
        score = ia_result["score"]
        if score >= thresholds.get("sentinel_min", 0.70):
            ia_result["mode"]    = "SENTINEL"
            ia_result["extreme"] = score >= thresholds.get("extreme", 0.85)
        elif score <= thresholds.get("mr_max", 0.45):
            ia_result["mode"]    = "MR"
            ia_result["extreme"] = False
        else:
            ia_result["mode"]    = "SKIP"
            ia_result["extreme"] = False
        return ia_result

    def _default_calm(self):
        return {
            "score": 0.10, "direction": "neutral", "event_type": "none",
            "conviction": 0.0, "consensus": True, "votes": [],
            "mode": "MR", "extreme": False, "price_confirmed": None,
        }
