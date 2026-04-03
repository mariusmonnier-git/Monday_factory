"""
🏭 MONDAY FACTORY v2 — Orchestrateur Principal
Dual Mode: MR (calme) + Sentinel (agité)
Double confirmation IA + prix
Entrée progressive + Kill switch + Mémoire

Usage:
    python main.py --mode paper
    python main.py --mode live
    python main.py --test-sentiment
    python main.py --memory-stats
"""

import sys
import json

# Force UTF-8 sur Windows (cp1252 ne supporte pas les emojis)
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
import time
import logging
import argparse
from datetime import datetime
from typing import List

import pytz
from dotenv import load_dotenv
load_dotenv()

import os
from src import config
from src.sentiment_v2 import SentimentAnalyzerV2
from src.strategies_v2 import (
    MeanReversionStrategy, SentinelStrategy,
    Direction, TradeSignal,
)
from src.exchange import HyperliquidConnector, TradeResult
from src.event_memory import EventMemory
from src.dashboard import start_dashboard

logger = logging.getLogger("monday_factory")


def setup_logging():
    log_level = getattr(logging, config.LOGGING.get("level", "INFO"))
    fmt = "%(asctime)s [%(levelname)s] %(name)s — %(message)s"
    handlers = []
    if config.LOGGING.get("console"): handlers.append(logging.StreamHandler(sys.stdout))
    if config.LOGGING.get("file"): handlers.append(logging.FileHandler(config.LOGGING["file"], encoding="utf-8"))
    logging.basicConfig(level=log_level, format=fmt, handlers=handlers)
    return logging.getLogger("monday_factory")


def send_notif(msg: str):
    """Envoie une notification Telegram. Token et chat_id lus depuis .env."""
    t = os.getenv("TELEGRAM_BOT_TOKEN", "") or config.NOTIFICATIONS.get("telegram_bot_token", "")
    c = os.getenv("TELEGRAM_CHAT_ID", "") or config.NOTIFICATIONS.get("telegram_chat_id", "")
    if not t or not c:
        return
    try:
        import requests
        requests.post(f"https://api.telegram.org/bot{t}/sendMessage",
            json={"chat_id": c, "text": msg, "parse_mode": "Markdown"}, timeout=10)
    except Exception as e:
        logger.debug(f"Telegram envoi échoué: {e}")


class MondayFactoryV2:
    """
    Le cerveau v2 — Dual Mode avec toutes les améliorations.
    
    TIMELINE DU WEEKEND/LUNDI:
    
    Vendredi 23h    → Bot passe en mode SENTINELLE
    Samedi-Dimanche → Scan news toutes les 15min
                      Si événement détecté → T1 Sentinel (30%)
                      Si prix confirme → T2 Sentinel (30%)
                      Kill switch 2h après T1
    Dimanche 23h    → Forex ouvre
                      Si Sentinel actif → T3 (40%)
                      Si calme → préparer MR
    Lundi 01h-03h   → MR entries (JPY à 01h, EUR à 03h)
    Lundi 08h-11h   → Fermer MR + phases sortie Sentinel
    Lundi 13h-14h   → Fermer tout Sentinel restant
    Lundi 22h       → Force close, rapport, mémoire
    """

    def __init__(self, mode="paper"):
        self.mode = mode
        self.tz = pytz.timezone(config.SCHEDULE.get("timezone", "Europe/Paris"))
        self.results: List[TradeResult] = []
        self.daily_pnl = 0.0

        # Exchange
        hl_cfg = config.HYPERLIQUID.copy()
        if mode == "paper": hl_cfg["testnet"] = True
        self.exchange = HyperliquidConnector(hl_cfg)

        # IA Sentiment v2
        self.sentiment = SentimentAnalyzerV2(config.SENTIMENT_V2, exchange=self.exchange)

        # Stratégies
        self.mr_strategies = {}
        for pair, cfg in config.MEAN_REVERSION.items():
            self.mr_strategies[pair] = MeanReversionStrategy(pair, cfg, config.RISK)

        self.sentinel = SentinelStrategy(
            config.SENTINEL, config.RISK,
            config.PROGRESSIVE_ENTRY, config.KILL_SWITCH,
        )

        # Mémoire
        self.memory = EventMemory(config.EVENT_MEMORY) if config.EVENT_MEMORY.get("enabled") else None

        # CSV History (enregistrement IA + trades pour learning & backtest)
        self._csv_history = self.sentiment.get_csv_history()

        # Cache des closes du vendredi (évite des appels API répétés)
        self._friday_closes: dict = {}

        # Funding monitoring
        self._funding_rates_history: list = []  # [(timestamp, {pair: rate}), ...]
        self._last_funding_check: float = 0.0

        # Drawdown tracking
        self._drawdown_state = self._load_drawdown_state()

        # État
        self.ia_result = None
        self.current_mode = None  # "MR", "SENTINEL", "SKIP"

    def print_banner(self):
        banner = """
╔════════════════════════════════════════════════════════════════╗
║                                                                ║
║     🏭  M O N D A Y   F A C T O R Y   v 2                    ║
║                                                                ║
║     DUAL MODE: Mean Reversion + Weekend Sentinel               ║
║     Double confirmation: IA multi-modèle + prix Hyperliquid    ║
║     Entrée progressive 30/30/40 + Kill switch 2h               ║
║                                                                ║
╚════════════════════════════════════════════════════════════════╝"""
        print(banner)
        m = "📝 PAPER" if self.mode == "paper" else "🔴 LIVE"
        logger.info(f"Mode: {m} | Capital: ${config.RISK['total_capital_usdc']:,}")
        logger.info(f"MR: {', '.join(config.MEAN_REVERSION.keys())}")
        logger.info(f"Sentinel: {', '.join(config.SENTINEL.keys())}")
        if self.memory:
            logger.info(self.memory.get_summary())
        print()

    # =================================================================
    # PHASE 1 — SENTINELLE WEEKEND (vendredi 23h → dimanche 23h)
    # =================================================================

    def phase1_weekend_sentinel(self):
        """
        Boucle de surveillance weekend.
        Scanne les news toutes les 15min.
        Si événement → T1 immédiatement → attend confirmation → T2.
        """
        logger.info("\n" + "=" * 60)
        logger.info("👁️ PHASE 1 — SENTINELLE WEEKEND")
        logger.info("=" * 60)

        scan_interval = config.SENTIMENT_V2.get("news_scan_interval_minutes", 15) * 60
        sentinel_active = False

        while True:
            now = datetime.now(self.tz)

            # Arrêter la sentinelle dimanche 23h (forex ouvre)
            if now.weekday() == 6 and now.hour >= 23:  # Dimanche 23h
                logger.info("⏰ Dimanche 23h — fin sentinelle, passage Phase 2")
                break

            # Scan IA
            logger.info(f"\n🔍 Scan #{int(time.time())} — {now.strftime('%A %H:%M')}")
            self.ia_result = self.sentiment.run()
            self.current_mode = self.ia_result.get("mode", "SKIP")

            # Monitoring funding rates (toutes les 10 min)
            funding_signals = self._check_funding_rates()
            if funding_signals:
                self._apply_funding_boost(funding_signals)
                # Recalculer le mode si le boost a changé le score
                score = self.ia_result.get("score", 0)
                thresholds = config.SENTIMENT_V2.get("thresholds", {})
                if score >= thresholds.get("sentinel_min", 0.70):
                    self.current_mode = "SENTINEL"
                elif score <= thresholds.get("mr_max", 0.45):
                    self.current_mode = "MR"
                self.ia_result["mode"] = self.current_mode

            # Si SENTINEL détecté et pas encore de T1
            if self.current_mode == "SENTINEL" and not sentinel_active:
                logger.info("🔴 ÉVÉNEMENT DÉTECTÉ — Activation Sentinel")
                send_notif(f"🔴 *SENTINEL ACTIVÉ*\n{self.ia_result.get('direction')} | "
                          f"Score: {self.ia_result.get('score'):.2f}")

                # T1 — Entrée immédiate 30%
                t1_signals = self.sentinel.generate_tranche1_signals(self.ia_result)
                for signal in t1_signals:
                    self._execute_sentinel_trade(signal, tranche=1)
                sentinel_active = True

                # Attendre avant de vérifier la confirmation prix pour T2
                logger.info("⏳ Attente confirmation prix (prochain scan)...")
                time.sleep(scan_interval)

                # Vérifier kill switch
                self._check_kill_switches()

                # Re-vérifier la confirmation prix MAINTENANT (pas la valeur périmée du run initial)
                self.ia_result = self.sentiment.check_price_confirmation(self.ia_result)

                # T2 — Si prix confirme après le délai
                if self.ia_result.get("price_confirmed"):
                    t2_signals = self.sentinel.generate_tranche2_signals(
                        self.ia_result, price_confirmed=True)
                    for signal in t2_signals:
                        self._execute_sentinel_trade(signal, tranche=2)
                else:
                    logger.info("❌ Prix ne confirme pas — pas de T2")

            # Si déjà en Sentinel, vérifier les positions
            elif sentinel_active:
                self._check_kill_switches()
                # Mettre à jour la confirmation prix
                self.ia_result = self.sentiment.check_price_confirmation(self.ia_result)

            logger.info(f"⏳ Prochain scan dans {scan_interval // 60} min...")
            time.sleep(scan_interval)

    # =================================================================
    # PHASE 2 — OUVERTURE FOREX (dimanche 23h)
    # =================================================================

    def phase2_forex_open(self):
        """
        Dimanche 23h — le forex ouvre.
        Si Sentinel actif → T3 (40%)
        Si calme → préparer le MR
        """
        logger.info("\n" + "=" * 60)
        logger.info("🌊 PHASE 2 — OUVERTURE FOREX (dimanche 23h)")
        logger.info("=" * 60)

        if self.current_mode == "SENTINEL":
            # Récupérer les prix actuels pour vérifier le profit de T1 avant T3
            current_prices = {}
            for pair in self.sentinel.positions:
                p = self.exchange.get_price(pair)
                if p:
                    current_prices[pair] = p
            # T3 — Pleine position uniquement si T1 est en profit
            t3_signals = self.sentinel.generate_tranche3_signals(current_prices)
            for signal in t3_signals:
                self._execute_sentinel_trade(signal, tranche=3)

            send_notif("🌊 *FOREX OUVERT* — T3 Sentinel activées")

        elif self.current_mode == "MR":
            logger.info("Weekend calme — préparation Mean Reversion lundi matin")
            send_notif("🟢 *Weekend calme* — MR prévu pour lundi matin")

        else:
            logger.info("Zone grise — pas de trade ce lundi")
            send_notif("⚪ *Zone grise* — pas de trade cette semaine")

    # =================================================================
    # PHASE 3 — MEAN REVERSION LUNDI MATIN (01h-11h)
    # =================================================================

    def phase3_mean_reversion(self):
        """
        Lundi 01h-11h — Mean Reversion dynamique sur JPY/USDC et EUR/USDC.

        Logique :
          • JPY : fenêtre d'entrée 01h-03h CET (session asiatique)
          • EUR : fenêtre d'entrée 03h-06h CET (fin session asiatique)
          • Entrée au MEILLEUR PRIX détecté dans la fenêtre (pic + reversal)
          • Sortie 08h-11h CET quand l'ouverture européenne comble le gap
          • Pas d'entrée si le weekend avait de grosses news (mode SENTINEL)
        """
        if self.current_mode == "SENTINEL":
            logger.info("📊 Phase 3 MR — Mode SENTINEL, suspendre le MR ce lundi")
            return
        if self.current_mode not in ("MR", None):
            logger.info(f"📊 Phase 3 MR — Mode {self.current_mode} → skip")
            return

        logger.info("\n" + "=" * 60)
        logger.info("📊 PHASE 3 — MEAN REVERSION DYNAMIQUE (Lundi matin)")
        logger.info("=" * 60)

        ia_score = self.ia_result.get("score", 0.0) if self.ia_result else 0.0

        # Pré-charger les closes du vendredi (une seule fois)
        for pair in config.MEAN_REVERSION:
            if pair not in self._friday_closes:
                fc = self.exchange.get_friday_close(pair)
                if fc:
                    self._friday_closes[pair] = fc
                    logger.info(f"[MR {pair}] Friday close: {fc:.6f}")
                else:
                    logger.warning(f"[MR {pair}] Friday close introuvable → skip")

        # Grouper par fenêtre d'entrée (window_start_hour)
        entry_groups: dict = {}
        for pair, cfg in config.MEAN_REVERSION.items():
            if pair not in self._friday_closes:
                continue                        # Pas de close → on ne peut pas trader
            h = cfg.get("entry_window_start_hour", 1)
            entry_groups.setdefault(h, []).append(pair)

        if not entry_groups:
            logger.warning("📊 Aucune paire MR avec friday_close disponible → skip phase 3")
            return

        # Traiter chaque groupe de paires dans l'ordre chronologique
        for start_hour in sorted(entry_groups.keys()):
            now = datetime.now(self.tz)
            if now.hour < start_hour:
                wait = (start_hour - now.hour) * 3600 - now.minute * 60 - now.second
                logger.info(
                    f"⏳ MR — attente {start_hour:02d}h CET "
                    f"({wait // 60}m {wait % 60}s)…"
                )
                time.sleep(max(wait, 0))

            for pair in entry_groups[start_hour]:
                friday_close = self._friday_closes[pair]
                strat        = self.mr_strategies[pair]

                # scan_entry_window bloque jusqu'à la fin de la fenêtre ou le signal
                signal = strat.scan_entry_window(
                    exchange     = self.exchange,
                    friday_close = friday_close,
                    tz           = self.tz,
                    ia_mode      = self.current_mode,
                    ia_score     = ia_score,
                )
                if signal:
                    self._execute_mr_trade(signal)

        # Surveiller les positions MR jusqu'à leur fermeture
        self._monitor_mr_with_exit_windows()

    # =================================================================
    # PHASE 4 — SORTIE SENTINEL EN PHASES (lundi 08h-14h)
    # =================================================================

    def phase4_sentinel_exits(self):
        """
        Sortie progressive des positions Sentinel.
        Phase 1: 30% à ouverture forex (fait en Phase 2)
        Phase 2: 30% à ouverture Londres (08h)
        Phase 3: 40% pic digestion (13h)
        """
        if self.current_mode != "SENTINEL":
            return

        logger.info("\n" + "=" * 60)
        logger.info("📤 PHASE 4 — SORTIE SENTINEL EN PHASES")
        logger.info("=" * 60)

        exit_checkpoints = [
            {"hour": 9,  "label": "Ouverture Londres"},
            {"hour": 13, "label": "Pic digestion"},
        ]

        for checkpoint in exit_checkpoints:
            now = datetime.now(self.tz)
            if now.hour < checkpoint["hour"]:
                wait = (checkpoint["hour"] - now.hour) * 3600 - now.minute * 60
                logger.info(f"⏳ Attente {checkpoint['label']} ({checkpoint['hour']}h)...")
                time.sleep(max(wait, 0))

            # Fermer partiellement les positions Sentinel selon la phase
            for pair in list(self.sentinel.positions.keys()):
                phase_cfg = self.sentinel.get_exit_phase(pair, checkpoint["hour"])
                if phase_cfg:
                    close_pct = phase_cfg["pct"]
                    result = self.exchange.close_position_partial(
                        pair, close_pct,
                        reason=f"📤 Sentinel sortie {close_pct:.0%}: {checkpoint['label']}")
                    if result:
                        self.results.append(result)
                        self.sentinel.mark_exit_phase_done(pair, checkpoint["hour"])
                        logger.info(f"[SENT {pair}] Sortie {close_pct:.0%} @ {checkpoint['label']}")
                        # Nettoyer le sentinel si la position est entièrement fermée
                        if pair not in self.exchange.positions:
                            del self.sentinel.positions[pair]

    # =================================================================
    # PHASE 5 — RAPPORT ET MÉMOIRE (lundi 22h)
    # =================================================================

    def phase5_report(self):
        """Ferme tout, génère le rapport, enregistre dans la mémoire."""
        logger.info("\n" + "=" * 60)
        logger.info("📋 PHASE 5 — RAPPORT FINAL")
        logger.info("=" * 60)

        # Fermer les positions restantes
        remaining = self.exchange.close_all(reason="📋 Fermeture fin de journée")
        self.results.extend(remaining)

        # Stats — P&L brut, frais totaux, P&L net
        total_pnl_gross = sum(r.pnl_usdc for r in self.results)
        total_fees      = sum(r.total_fees_usdc for r in self.results)
        total_pnl_net   = sum(r.pnl_net_usdc for r in self.results)
        wins   = [r for r in self.results if r.pnl_net_usdc > 0]
        losses = [r for r in self.results if r.pnl_net_usdc <= 0]
        wr = len(wins) / max(len(self.results), 1) * 100

        report = f"""
╔════════════════════════════════════════════════════════════════╗
║                   📋 RAPPORT MONDAY FACTORY v2                 ║
╠════════════════════════════════════════════════════════════════╣
║  Date:     {datetime.now(self.tz).strftime('%Y-%m-%d')}                                          ║
║  Mode:     {self.current_mode or 'N/A':12s}                                     ║
║  Trades:   {len(self.results):3d}  |  Wins: {len(wins):2d}  |  Losses: {len(losses):2d}              ║
║  Win Rate: {wr:5.1f}%                                               ║
║  P&L brut: ${total_pnl_gross:+10.2f}                                    ║
║  Frais:    ${total_fees:10.2f}  (taker+spread+slip+fund)          ║
║  P&L NET:  ${total_pnl_net:+10.2f}  ← résultat réel               ║
║  IA Score: {self.ia_result.get('score', 0) if self.ia_result else 0:.2f}  |  Consensus: {'OUI' if self.ia_result and self.ia_result.get('consensus') else 'NON':3s}                      ║
║  Prix OK:  {'OUI' if self.ia_result and self.ia_result.get('price_confirmed') else 'NON':3s}                                                ║
╚════════════════════════════════════════════════════════════════╝"""
        print(report)

        for r in self.results:
            e = "🟢" if r.pnl_net_usdc > 0 else "🔴"
            logger.info(
                f"  {e} {r.pair}: {r.direction.upper()} "
                f"brut=${r.pnl_usdc:+.2f} frais=${r.total_fees_usdc:.2f} "
                f"net=${r.pnl_net_usdc:+.2f} | {r.reason_exit}"
            )

        cycle_date = datetime.now(self.tz).strftime('%Y-%m-%d')

        # Enregistrer dans la mémoire legacy (event_memory.json)
        if self.memory and self.ia_result:
            self.memory.record_event({
                "date": cycle_date,
                "event_type": self.ia_result.get("event_type", "none"),
                "score": self.ia_result.get("score", 0),
                "direction": self.ia_result.get("direction", "neutral"),
                "mode": self.current_mode,
                "ia_correct": None,
                "price_confirmed": self.ia_result.get("price_confirmed"),
                "consensus": self.ia_result.get("consensus"),
                "total_pnl": round(total_pnl_gross, 2),
                "trades": [{"pair": r.pair, "pnl": r.pnl_usdc} for r in self.results],
                "description": self.ia_result.get("reason", ""),
            })

        # Enregistrer dans le CSV history (trades + outcome IA)
        if self._csv_history:
            try:
                for r in self.results:
                    self._csv_history.record_trade(r, self.ia_result)
                # Labéliser l'outcome IA du cycle
                self._csv_history.update_ia_outcome(
                    cycle_date=cycle_date,
                    ia_correct=total_pnl_net > 0,
                    pnl_net=total_pnl_net,
                )
                stats = self._csv_history.get_stats()
                logger.info(
                    f"📊 CSV History: {stats['trades_total']} trades, "
                    f"{stats['ia_events_labeled']} cycles labélisés, "
                    f"précision IA={stats['ia_accuracy']:.0%}"
                )
            except Exception as e:
                logger.warning(f"CSV History enregistrement échoué (non bloquant): {e}")

        # Mettre à jour le drawdown hebdo/mensuel
        self._update_drawdown(total_pnl_net)

        send_notif(
            f"📋 *RAPPORT v2*\nMode: {self.current_mode}\n"
            f"Trades: {len(self.results)} | WR: {wr:.0f}%\n"
            f"P&L brut: ${total_pnl_gross:+.2f} | Net: ${total_pnl_net:+.2f}\n"
            f"Drawdown: sem=${self._drawdown_state.get('weekly_pnl', 0):+.2f} "
            f"mois=${self._drawdown_state.get('monthly_pnl', 0):+.2f}"
        )

        # Auto-retraining depuis CSV history (priorité) ou mémoire legacy
        if config.LOCAL_MODEL.get("retrain_on_cycle_end"):
            try:
                local_model = self.sentiment.get_local_model()
                if local_model:
                    if self._csv_history:
                        local_model.update_from_csv(".")
                    elif self.memory and self.memory.events:
                        local_model.update_from_outcomes(self.memory.events)
                    logger.info(
                        f"🤖 Local model mis à jour: {local_model.get_stats()}"
                    )
            except Exception as e:
                logger.warning(f"Retraining local model échoué (non bloquant): {e}")

    # =================================================================
    # UTILITAIRES INTERNES
    # =================================================================

    # =================================================================
    # FUNDING RATE MONITORING (pendant le weekend)
    # =================================================================

    def _check_funding_rates(self) -> dict:
        """
        Vérifie les funding rates actuels sur toutes les paires.
        Retourne un dict avec les signaux de funding.

        Un funding rate extrêmement positif sur une paire = le marché est
        surchargé en longs → signal que le prix va probablement baisser
        (confirmation pour shorter / signal de retournement).
        """
        funding_cfg = getattr(config, "FUNDING_MONITOR", {})
        if not funding_cfg.get("enabled", False):
            return {}

        now = time.time()
        check_interval = funding_cfg.get("check_interval_minutes", 10) * 60

        # Ne pas checker trop souvent
        if now - self._last_funding_check < check_interval:
            return {}

        self._last_funding_check = now

        rates = self.exchange.get_all_funding_rates()
        if not rates:
            return {}

        # Stocker l'historique
        self._funding_rates_history.append((now, rates))
        # Garder max 100 entrées
        if len(self._funding_rates_history) > 100:
            self._funding_rates_history = self._funding_rates_history[-100:]

        extreme_threshold = funding_cfg.get("extreme_rate_threshold", 0.0005)
        signal_boost = funding_cfg.get("signal_boost", 0.10)
        log_all = funding_cfg.get("log_all_rates", True)

        signals = {}
        for pair, rate in rates.items():
            abs_rate = abs(rate)

            if log_all:
                emoji = "🔥" if abs_rate >= extreme_threshold else "📊"
                logger.info(
                    f"  {emoji} Funding {pair}: {rate:+.6f} "
                    f"({rate * 100:+.4f}%/8h)"
                )

            if abs_rate >= extreme_threshold:
                # Funding positif = longs paient → marché surchargé en longs
                # → signal baissier (confirme un short MR)
                # Funding négatif = shorts paient → marché surchargé en shorts
                # → signal haussier (confirme un long MR)
                direction = "SHORT" if rate > 0 else "LONG"
                signals[pair] = {
                    "rate": rate,
                    "direction": direction,
                    "boost": signal_boost,
                    "reason": (
                        f"Funding extrême {rate:+.6f} → marché surchargé "
                        f"{'longs' if rate > 0 else 'shorts'} → confirme {direction}"
                    ),
                }
                logger.info(
                    f"  🔥 FUNDING EXTRÊME {pair}: {rate:+.6f} "
                    f"→ signal {direction} (boost +{signal_boost:.0%})"
                )
                send_notif(
                    f"🔥 *FUNDING EXTRÊME*\n{pair}: {rate:+.6f}/8h\n"
                    f"Marché surchargé → signal {direction}"
                )

        return signals

    def _apply_funding_boost(self, funding_signals: dict):
        """
        Applique le boost de funding au score IA si les signaux confirment.
        Modifie self.ia_result in-place.
        """
        if not self.ia_result or not funding_signals:
            return

        ia_direction = self.ia_result.get("direction", "neutral")
        boost_total = 0.0

        for pair, sig in funding_signals.items():
            # Le funding confirme si sa direction est cohérente avec l'IA
            funding_dir = sig["direction"].lower()
            if ia_direction == funding_dir or ia_direction == "neutral":
                boost_total += sig["boost"]
                logger.info(
                    f"  📈 Funding {pair} confirme direction IA → boost +{sig['boost']:.2f}"
                )

        if boost_total > 0:
            old_score = self.ia_result.get("score", 0)
            new_score = min(old_score + boost_total, 1.0)
            self.ia_result["score"] = new_score
            self.ia_result["funding_boost"] = boost_total
            logger.info(
                f"  📈 Score IA ajusté par funding: {old_score:.2f} → {new_score:.2f} "
                f"(+{boost_total:.2f})"
            )

    # =================================================================
    # DRAWDOWN HEBDO / MENSUEL
    # =================================================================

    def _load_drawdown_state(self) -> dict:
        """Charge l'état de drawdown depuis le fichier JSON."""
        dd_cfg = getattr(config, "DRAWDOWN_LIMITS", {})
        state_file = dd_cfg.get("state_file", "drawdown_state.json")
        try:
            with open(state_file, "r") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {
                "weekly_pnl": 0.0,
                "monthly_pnl": 0.0,
                "week_start": datetime.now(self.tz).strftime("%Y-%m-%d"),
                "month_start": datetime.now(self.tz).strftime("%Y-%m"),
                "paused_until": None,
            }

    def _save_drawdown_state(self):
        """Sauvegarde l'état de drawdown."""
        dd_cfg = getattr(config, "DRAWDOWN_LIMITS", {})
        state_file = dd_cfg.get("state_file", "drawdown_state.json")
        try:
            with open(state_file, "w") as f:
                json.dump(self._drawdown_state, f, indent=2)
        except Exception as e:
            logger.warning(f"Erreur sauvegarde drawdown: {e}")

    def _check_drawdown_limits(self) -> bool:
        """
        Vérifie les limites de drawdown.
        Retourne True si le bot doit s'arrêter (pause).
        """
        dd_cfg = getattr(config, "DRAWDOWN_LIMITS", {})
        if not dd_cfg.get("enabled", False):
            return False

        state = self._drawdown_state
        now = datetime.now(self.tz)
        capital = config.RISK.get("total_capital_usdc", 10000)

        # Vérifier si on est en pause
        if state.get("paused_until"):
            try:
                pause_end = datetime.strptime(state["paused_until"], "%Y-%m-%d")
                pause_end = self.tz.localize(pause_end)
                if now < pause_end:
                    days_left = (pause_end - now).days
                    logger.warning(
                        f"⛔ Bot en PAUSE drawdown jusqu'au {state['paused_until']} "
                        f"({days_left} jours restants)"
                    )
                    send_notif(
                        f"⛔ *BOT EN PAUSE*\nDrawdown limit atteinte\n"
                        f"Reprise: {state['paused_until']}"
                    )
                    return True
                else:
                    # Pause terminée
                    state["paused_until"] = None
                    logger.info("✅ Pause drawdown terminée — reprise du trading")
            except ValueError:
                state["paused_until"] = None

        # Reset hebdomadaire (chaque lundi)
        current_week = now.strftime("%Y-W%W")
        if state.get("week_start") != current_week:
            old_weekly = state.get("weekly_pnl", 0)
            state["weekly_pnl"] = 0.0
            state["week_start"] = current_week
            logger.info(f"📊 Reset drawdown hebdo (semaine précédente: ${old_weekly:+.2f})")

        # Reset mensuel
        current_month = now.strftime("%Y-%m")
        if state.get("month_start") != current_month:
            old_monthly = state.get("monthly_pnl", 0)
            state["monthly_pnl"] = 0.0
            state["month_start"] = current_month
            logger.info(f"📊 Reset drawdown mensuel (mois précédent: ${old_monthly:+.2f})")

        # Check limites
        weekly_max = dd_cfg.get("weekly_max_loss_pct", 3.0)
        monthly_max = dd_cfg.get("monthly_max_loss_pct", 6.0)

        weekly_pnl_pct = (state.get("weekly_pnl", 0) / capital) * 100
        monthly_pnl_pct = (state.get("monthly_pnl", 0) / capital) * 100

        if weekly_pnl_pct <= -weekly_max:
            # Pause 1 semaine
            from datetime import timedelta
            pause_date = (now + timedelta(days=7)).strftime("%Y-%m-%d")
            state["paused_until"] = pause_date
            self._save_drawdown_state()
            logger.warning(
                f"⛔ DRAWDOWN HEBDO atteint: {weekly_pnl_pct:+.1f}% "
                f"(limite -{weekly_max}%) → pause jusqu'au {pause_date}"
            )
            send_notif(
                f"⛔ *DRAWDOWN HEBDO*\nP&L semaine: {weekly_pnl_pct:+.1f}%\n"
                f"Pause jusqu'au {pause_date}"
            )
            return True

        if monthly_pnl_pct <= -monthly_max:
            # Pause 2 semaines
            from datetime import timedelta
            pause_date = (now + timedelta(days=14)).strftime("%Y-%m-%d")
            state["paused_until"] = pause_date
            self._save_drawdown_state()
            logger.warning(
                f"⛔ DRAWDOWN MENSUEL atteint: {monthly_pnl_pct:+.1f}% "
                f"(limite -{monthly_max}%) → pause jusqu'au {pause_date}"
            )
            send_notif(
                f"⛔ *DRAWDOWN MENSUEL*\nP&L mois: {monthly_pnl_pct:+.1f}%\n"
                f"Pause 2 semaines jusqu'au {pause_date}"
            )
            return True

        return False

    def _update_drawdown(self, pnl_net: float):
        """Met à jour les compteurs de drawdown avec le P&L net du cycle."""
        self._drawdown_state["weekly_pnl"] = self._drawdown_state.get("weekly_pnl", 0) + pnl_net
        self._drawdown_state["monthly_pnl"] = self._drawdown_state.get("monthly_pnl", 0) + pnl_net
        self._save_drawdown_state()
        logger.info(
            f"📊 Drawdown mis à jour: semaine=${self._drawdown_state['weekly_pnl']:+.2f} "
            f"mois=${self._drawdown_state['monthly_pnl']:+.2f}"
        )

    def _execute_sentinel_trade(self, signal: TradeSignal, tranche: int):
        """Exécute un trade Sentinel et enregistre la position."""
        current_price = self.exchange.get_price(signal.pair)
        if not current_price:
            logger.error(f"Prix indisponible pour {signal.pair}")
            return

        signal.entry_price = current_price
        cfg = config.SENTINEL.get(signal.pair, {})
        sl_pct = cfg.get("sl_pct", 0.01)

        if signal.direction == Direction.LONG:
            signal.stop_loss = current_price * (1 - sl_pct)
        else:
            signal.stop_loss = current_price * (1 + sl_pct)

        order_id = self.exchange.open_position(
            pair=signal.pair, direction=signal.direction.value,
            size_usdc=signal.size_usdc, leverage=signal.leverage,
            stop_loss=signal.stop_loss, take_profit=0,
        )

        if order_id:
            self.sentinel.register_position(
                signal.pair, signal.direction, signal.event_type,
                tranche, signal.size_usdc, current_price,
                signal.leverage, sl_pct,
            )

    def _execute_mr_trade(self, signal: TradeSignal):
        """Exécute un trade Mean Reversion."""
        order_id = self.exchange.open_position(
            pair=signal.pair, direction=signal.direction.value,
            size_usdc=signal.size_usdc, leverage=signal.leverage,
            stop_loss=signal.stop_loss, take_profit=signal.take_profit,
        )
        if order_id:
            send_notif(f"🎯 *MR TRADE*\n{signal.pair} {signal.direction.value.upper()}\n"
                      f"${signal.size_usdc:.0f} x{signal.leverage}")

    def _check_kill_switches(self):
        """Vérifie le kill switch sur toutes les positions Sentinel."""
        for pair in list(self.sentinel.positions.keys()):
            pos = self.sentinel.positions[pair]
            current = self.exchange.get_price(pair)
            if current and self.sentinel.check_kill_switch(pair, current, pos.avg_entry):
                result = self.exchange.close_position(pair, reason="⚡ KILL SWITCH 2h")
                if result:
                    self.results.append(result)
                    del self.sentinel.positions[pair]
                    send_notif(f"⚡ *KILL SWITCH*\n{pair} fermé — P&L net: ${result.pnl_net_usdc:+.2f}")

    def _monitor_mr_with_exit_windows(self):
        """
        Surveille les positions MR avec des fenêtres de sortie par paire.

        Pour chaque paire :
          • Dès exit_window_start_hour : vérifie si le gap est comblé (≥ tp_fill_pct)
          • À exit_window_max_hour     : force close même si le TP n'est pas atteint
        """
        if not any(p in self.exchange.positions for p in config.MEAN_REVERSION):
            logger.info("📊 Aucune position MR ouverte → skip monitoring")
            return

        logger.info("📊 Monitoring MR — attente fenêtres de sortie (08h-11h CET)…")

        while True:
            now    = datetime.now(self.tz)
            closed = self.exchange.check_stops_and_targets()
            self.results.extend(closed)

            mr_open = [p for p in list(self.exchange.positions)
                       if p in config.MEAN_REVERSION]

            if not mr_open:
                logger.info("📊 Toutes les positions MR fermées")
                break

            for pair in mr_open:
                mr_cfg   = config.MEAN_REVERSION[pair]
                exit_min = mr_cfg.get("exit_window_start_hour", 8)
                exit_max = mr_cfg.get("exit_window_max_hour",  11)

                if now.hour < exit_min:
                    continue    # Pas encore dans la fenêtre de sortie

                pos     = self.exchange.positions.get(pair)
                current = self.exchange.get_price(pair)
                if not pos or not current:
                    continue

                friday_close = self._friday_closes.get(pair)

                # ── Vérifier comblement du gap ──────────────────────────────
                if friday_close:
                    orig_gap   = abs(pos.entry_price - friday_close)
                    curr_gap   = abs(current - friday_close)
                    filled_pct = (
                        1.0 - curr_gap / orig_gap
                        if orig_gap > 0 else 1.0
                    )
                    tp_target  = mr_cfg.get("tp_fill_pct", 0.60)

                    if filled_pct >= tp_target:
                        r = self.exchange.close_position(
                            pair,
                            reason=f"🟢 Gap comblé {filled_pct:.0%} (cible {tp_target:.0%})",
                        )
                        if r:
                            self.results.append(r)
                            logger.info(
                                f"[MR {pair}] ✅ TP: gap comblé {filled_pct:.0%} "
                                f"| P&L brut ${r.pnl_usdc:+.2f} net ${r.pnl_net_usdc:+.2f}"
                            )
                        continue

                # ── Force close fin de fenêtre ──────────────────────────────
                if now.hour >= exit_max:
                    r = self.exchange.close_position(
                        pair,
                        reason=f"⏰ Fin fenêtre MR ({exit_max:02d}h CET)",
                    )
                    if r:
                        self.results.append(r)
                        logger.info(
                            f"[MR {pair}] ⏰ Force close {exit_max:02d}h "
                            f"| P&L brut ${r.pnl_usdc:+.2f} net ${r.pnl_net_usdc:+.2f}"
                        )

            time.sleep(30)     # Vérification toutes les 30s

    def _monitor_mr(self):
        """Alias de compatibilité → délègue à _monitor_mr_with_exit_windows."""
        self._monitor_mr_with_exit_windows()

    # =================================================================
    # BOUCLE PRINCIPALE
    # =================================================================

    def run(self):
        """Exécution complète: vendredi soir → lundi soir."""
        self.print_banner()

        # Créer les dossiers data/ si nécessaires
        for d in ["data", "data/history", "data/models"]:
            os.makedirs(d, exist_ok=True)

        # Dashboard web (port 5555)
        start_dashboard()

        if not self.exchange.connect():
            logger.error("❌ Connexion Hyperliquid échouée")
            return

        now = datetime.now(self.tz)

        # En mode --force, on peut lancer n'importe quand
        if "--force" not in sys.argv:
            # Vérifier qu'on est entre vendredi soir et lundi soir
            if now.weekday() not in (4, 5, 6, 0):  # Ven, Sam, Dim, Lun
                logger.warning(f"Pas le bon jour (weekday={now.weekday()}). "
                              f"Utiliser --force pour forcer.")
                return

        logger.info("🟢 Démarrage Monday Factory v2")

        # Vérifier les limites de drawdown avant de trader
        if self._check_drawdown_limits():
            logger.warning("⛔ Drawdown limit atteinte → arrêt du bot ce weekend")
            return

        # Phase 1 — Sentinelle weekend (si on est vendredi, samedi ou dimanche)
        if now.weekday() in (4, 5, 6):
            self.phase1_weekend_sentinel()
        else:
            # Si on démarre lundi, faire un scan rapide
            logger.info("Démarrage lundi — scan IA rapide...")
            self.ia_result = self.sentiment.run()
            self.current_mode = self.ia_result.get("mode", "SKIP")

        # Phase 2 — Ouverture forex
        self.phase2_forex_open()

        # Phase 3 — Mean Reversion (si calme)
        self.phase3_mean_reversion()

        # Phase 4 — Sorties Sentinel (si agité)
        self.phase4_sentinel_exits()

        # Phase 5 — Rapport
        self.phase5_report()

        logger.info("\n🏁 Monday Factory v2 terminée. Rendez-vous vendredi prochain !")


# =================================================================
# POINT D'ENTRÉE
# =================================================================

def main():
    parser = argparse.ArgumentParser(description="🏭 Monday Factory v2")
    parser.add_argument("--mode", choices=["paper", "live"], default="paper")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--test-sentiment", action="store_true")
    parser.add_argument("--memory-stats", action="store_true")
    parser.add_argument("--status", action="store_true", help="Healthcheck: retourne 0 si le bot est OK")
    args = parser.parse_args()

    # Healthcheck rapide pour Docker (pas besoin de logging)
    if args.status:
        try:
            import requests
            r = requests.get("http://127.0.0.1:5555/api/health", timeout=3)
            if r.status_code == 200:
                print("OK")
                sys.exit(0)
        except Exception:
            pass
        sys.exit(1)

    # Créer les dossiers data/ avant le logging (qui écrit dans data/)
    for d in ["data", "data/history", "data/models"]:
        os.makedirs(d, exist_ok=True)

    setup_logging()

    if args.test_sentiment:
        logger.info("🧪 Test filtre IA v2...")
        hl_cfg = config.HYPERLIQUID.copy()
        hl_cfg["testnet"] = True
        exchange = HyperliquidConnector(hl_cfg)
        exchange.connect()
        analyzer = SentimentAnalyzerV2(config.SENTIMENT_V2, exchange=exchange)
        result = analyzer.run()
        print(json.dumps(result, indent=2, default=str))
        return

    if args.memory_stats:
        mem = EventMemory(config.EVENT_MEMORY)
        print(mem.get_summary())
        for et in ["geo", "macro_hawkish", "macro_dovish", "geo_mideast"]:
            cal = mem.get_calibration(et)
            if cal: print(f"  {et}: {cal}")
        return

    if args.mode == "live":
        print("\n" + "⚠️ " * 20)
        print("⚠️  MODE LIVE — ARGENT RÉEL  ⚠️")
        print("⚠️ " * 20)
        if input("\nTaper 'JE CONFIRME': ") != "JE CONFIRME":
            print("Annulé."); return

    bot = MondayFactoryV2(mode=args.mode)
    bot.run()


if __name__ == "__main__":
    import json
    main()
