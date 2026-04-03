"""
🏭 MONDAY FACTORY v2 — Stratégies
Mean Reversion (weekends calmes) + Weekend Sentinel (weekends agités)
Avec entrée progressive et kill switch
"""

import time
import logging
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List
from datetime import datetime

logger = logging.getLogger("monday_factory.strategies")


class Direction(Enum):
    LONG = "long"
    SHORT = "short"
    NONE = "none"


@dataclass
class TradeSignal:
    pair: str
    direction: Direction
    entry_price: float
    stop_loss: float
    take_profit: float
    size_usdc: float
    leverage: int
    strategy: str              # "mean_reversion" ou "sentinel"
    reason: str
    tranche: int = 1           # 1, 2, ou 3 (entrée progressive)
    total_tranches: int = 1
    confidence: float = 0.0
    event_type: str = ""


@dataclass
class SentinelPosition:
    """Position Sentinel avec gestion des tranches et phases de sortie."""
    pair: str
    direction: Direction
    event_type: str
    # Tranches d'entrée
    tranche1_size: float = 0.0
    tranche1_price: float = 0.0
    tranche1_time: str = ""
    tranche2_size: float = 0.0
    tranche2_price: float = 0.0
    tranche2_time: str = ""
    tranche3_size: float = 0.0
    tranche3_price: float = 0.0
    tranche3_time: str = ""
    # État
    total_size: float = 0.0
    avg_entry: float = 0.0
    current_tranche: int = 0    # 0=pas encore, 1=T1 faite, 2=T1+T2, 3=toutes
    leverage: int = 1
    stop_loss: float = 0.0
    # Kill switch
    entry_timestamp: float = 0.0
    kill_switch_checked: bool = False
    # Phases de sortie déjà exécutées (stocke les hour_cet)
    exit_phases_done: set = field(default_factory=set)


# ============================================================
# MEAN REVERSION (inchangé, weekends calmes)
# ============================================================

class MeanReversionStrategy:
    """
    Mean Reversion sur JPY/USDC et EUR/USDC.

    Logique :
      • La session asiatique (01h-03h CET pour JPY, 03h-06h pour EUR) crée
        un drift en faible liquidité — ce n'est pas fondamental.
      • On scanne la fenêtre d'entrée pour détecter le PRIX LE PLUS ATTRACTIF
        (pic de déviation) puis on attend une confirmation de reversal.
      • On vérifie que le mouvement DÉCÉLÈRE (pas en train d'accélérer)
        avant d'entrer — évite les faux reversals.
      • On sort entre 08h et 11h CET quand l'ouverture européenne ramène
        le prix vers le close du vendredi.
      • Si l'IA détecte un événement majeur ce weekend (mode SENTINEL),
        on n'entre pas — le mean reversion ne s'applique plus.
    """

    def __init__(self, pair: str, pair_config: dict, risk_config: dict):
        self.pair = pair
        self.cfg  = pair_config
        self.risk = risk_config
        # Buffer de prix pour détection accélération/décélération
        self._price_buffer: list = []   # [(timestamp, price), ...]
        self._peak_velocity: float = 0.0  # Vélocité max observée

    # ─── Détection accélération / décélération ──────────────────────────────

    def _compute_velocity(self, friday_close: float) -> dict:
        """
        Calcule la vélocité et l'accélération du prix par rapport au friday_close.

        Retourne:
          {
            "velocity": float,       # Vitesse actuelle (gap%/min, signé)
            "peak_velocity": float,  # Pic de vélocité observé (abs)
            "is_decelerating": bool, # True si le mouvement ralentit
            "decel_ratio": float,    # (peak - current) / peak
            "readings": int,         # Nombre de lectures dans le buffer
          }
        """
        if len(self._price_buffer) < 2:
            return {
                "velocity": 0.0, "peak_velocity": 0.0,
                "is_decelerating": False, "decel_ratio": 0.0,
                "readings": len(self._price_buffer),
            }

        # Calculer les gaps% successifs par rapport au friday_close
        gaps = []
        for ts, price in self._price_buffer:
            gap_pct = (price - friday_close) / friday_close * 100
            gaps.append((ts, gap_pct))

        # Vélocité = variation du gap entre les 2 dernières lectures
        # (combien le gap augmente ou diminue par minute)
        velocities = []
        for i in range(1, len(gaps)):
            dt_min = max((gaps[i][0] - gaps[i-1][0]) / 60.0, 0.01)
            v = abs(gaps[i][1]) - abs(gaps[i-1][1])  # Positif = s'éloigne
            velocities.append(v / dt_min)

        current_velocity = velocities[-1] if velocities else 0.0
        abs_current = abs(current_velocity)

        # Mettre à jour le pic de vélocité (abs)
        if abs_current > self._peak_velocity:
            self._peak_velocity = abs_current

        # Le mouvement décélère si la vélocité actuelle est significativement
        # inférieure au pic observé
        decel_ratio = 0.0
        if self._peak_velocity > 0:
            decel_ratio = (self._peak_velocity - abs_current) / self._peak_velocity

        return {
            "velocity": current_velocity,
            "peak_velocity": self._peak_velocity,
            "is_decelerating": decel_ratio > 0,
            "decel_ratio": decel_ratio,
            "readings": len(self._price_buffer),
        }

    def _add_price_reading(self, price: float, max_readings: int = 10):
        """Ajoute une lecture de prix au buffer (FIFO)."""
        self._price_buffer.append((time.time(), price))
        if len(self._price_buffer) > max_readings:
            self._price_buffer.pop(0)

    def _reset_velocity_tracker(self):
        """Remet à zéro le tracker de vélocité pour un nouveau scan."""
        self._price_buffer = []
        self._peak_velocity = 0.0

    # ─── Scan de la fenêtre d'entrée ─────────────────────────────────────────

    def scan_entry_window(
        self,
        exchange,
        friday_close: float,
        tz,
        ia_mode: Optional[str] = None,
        ia_score: float = 0.0,
    ) -> Optional[TradeSignal]:
        """
        Scanne la fenêtre d'entrée configurée et retourne le meilleur signal.

        Algorithme :
          1. Attendre le début de la fenêtre (entry_window_start_hour).
          2. Toutes les N minutes, lire le prix.
          3. Tracker le pic de déviation (gap max depuis friday_close).
          4. Entrer quand le prix recule de reversal_threshold_pct depuis le pic
             → c'est le signe que le drift se retourne.
          5. Si aucun reversal avant la fin de la fenêtre ET gap > min_gap :
             entrer quand même avec 50% de la taille normale (last-chance).
          6. Ne pas entrer si ia_mode == "SENTINEL" (gros événement weekend).
        """
        # Gate : événement majeur → MR trop risqué
        if self.cfg.get("gate_on_sentinel", True) and ia_mode == "SENTINEL":
            logger.info(f"[MR {self.pair}] Mode SENTINEL → MR suspendu pour cette semaine")
            return None

        if friday_close <= 0:
            logger.warning(f"[MR {self.pair}] Friday close invalide ({friday_close}) → skip")
            return None

        window_start      = self.cfg.get("entry_window_start_hour", 1)
        window_end        = self.cfg.get("entry_window_end_hour",   3)
        scan_interval_sec = self.cfg.get("entry_scan_interval_min", 5) * 60
        reversal_thresh   = self.cfg.get("reversal_threshold_pct", 0.20)
        min_gap           = self.cfg.get("min_gap_pct", 0.02)

        # Charger la config accélération
        from src import config as _cfg
        accel_cfg = getattr(_cfg, "ACCELERATION", {})
        accel_enabled   = accel_cfg.get("enabled", False)
        decel_threshold = accel_cfg.get("decel_ratio", 0.30)
        min_readings    = accel_cfg.get("min_readings", 3)
        max_readings    = accel_cfg.get("lookback_readings", 5) * 2  # Buffer 2x

        peak_price: Optional[float] = None
        peak_dev: float = 0.0          # Déviation max observée
        direction: Optional[Direction] = None

        # Reset le tracker de vélocité pour ce nouveau scan
        self._reset_velocity_tracker()

        logger.info(
            f"[MR {self.pair}] 👁️  Scan entrée {window_start:02d}h-{window_end:02d}h CET "
            f"| friday_close={friday_close:.6f} | gap_min={min_gap}% "
            f"| accel_detect={'ON' if accel_enabled else 'OFF'}"
        )

        while True:
            now = datetime.now(tz)

            # ── Attendre le début de la fenêtre ──────────────────────────────
            if now.hour < window_start:
                wait = (window_start - now.hour) * 3600 - now.minute * 60 - now.second
                logger.info(
                    f"[MR {self.pair}] ⏳ Début fenêtre dans {wait // 60}m {wait % 60}s…"
                )
                time.sleep(max(wait, 0))
                continue

            # ── Fin de fenêtre ────────────────────────────────────────────────
            if now.hour >= window_end:
                if peak_price and direction and peak_dev >= min_gap / 100:
                    current = exchange.get_price(self.pair)
                    if current:
                        logger.info(
                            f"[MR {self.pair}] ⏰ Fin fenêtre — last-chance entry "
                            f"@ {current:.6f} (50% taille)"
                        )
                        return self._build_signal(
                            current, friday_close, ia_score,
                            reason_suffix="last-chance fin fenêtre",
                            size_multiplier=0.50,
                        )
                logger.info(f"[MR {self.pair}] Fin fenêtre sans entry valide → skip")
                return None

            # ── Lecture prix ──────────────────────────────────────────────────
            current = exchange.get_price(self.pair)
            if not current:
                time.sleep(scan_interval_sec)
                continue

            # Enregistrer la lecture pour le calcul d'accélération
            if accel_enabled:
                self._add_price_reading(current, max_readings)

            gap_pct = (current - friday_close) / friday_close * 100
            abs_gap = abs(gap_pct)

            # Gap trop petit pour être tradé
            if abs_gap < min_gap:
                logger.debug(
                    f"[MR {self.pair}] Gap {gap_pct:+.4f}% < {min_gap}% → attente"
                )
                time.sleep(scan_interval_sec)
                continue

            # Fixer la direction à la première lecture avec gap suffisant
            if direction is None:
                direction = Direction.SHORT if gap_pct > 0 else Direction.LONG
                logger.info(
                    f"[MR {self.pair}] Direction fixée: {direction.value.upper()} "
                    f"(gap initial {gap_pct:+.4f}%)"
                )

            # Mettre à jour le pic de déviation
            if abs_gap > peak_dev:
                peak_dev   = abs_gap
                peak_price = current
                logger.info(
                    f"[MR {self.pair}] 📈 Nouveau pic: {current:.6f} "
                    f"(gap {gap_pct:+.4f}%)"
                )

            # Détecter le reversal depuis le pic
            if peak_dev > 0:
                retrace_pct = (peak_dev - abs_gap) / peak_dev
                if retrace_pct >= reversal_thresh:
                    # ── Check accélération avant d'entrer ────────────────
                    if accel_enabled:
                        vel_info = self._compute_velocity(friday_close)
                        if vel_info["readings"] >= min_readings:
                            if vel_info["velocity"] > 0 and vel_info["decel_ratio"] < decel_threshold:
                                # Le prix accélère encore → ne pas entrer maintenant
                                logger.info(
                                    f"[MR {self.pair}] ⏸️  Reversal détecté MAIS prix "
                                    f"accélère encore (vélocité={vel_info['velocity']:.4f}, "
                                    f"décel={vel_info['decel_ratio']:.0%} < "
                                    f"seuil {decel_threshold:.0%}) → on attend"
                                )
                                time.sleep(scan_interval_sec)
                                continue
                            else:
                                logger.info(
                                    f"[MR {self.pair}] ✅ Décélération confirmée "
                                    f"(décel={vel_info['decel_ratio']:.0%} ≥ "
                                    f"{decel_threshold:.0%}) → entrée validée"
                                )

                    logger.info(
                        f"[MR {self.pair}] 🔄 Reversal détecté! "
                        f"pic={peak_price:.6f} now={current:.6f} "
                        f"retrace={retrace_pct:.1%} ≥ seuil={reversal_thresh:.0%}"
                    )
                    return self._build_signal(
                        current, friday_close, ia_score,
                        reason_suffix=f"reversal {retrace_pct:.0%} depuis pic",
                        size_multiplier=1.0,
                    )

            time.sleep(scan_interval_sec)

    # ─── Construction du signal ───────────────────────────────────────────────

    def _build_signal(
        self,
        current_price: float,
        friday_close: float,
        ia_score: float = 0.0,
        reason_suffix: str = "",
        size_multiplier: float = 1.0,
    ) -> Optional[TradeSignal]:
        """Construit un TradeSignal à partir du prix actuel et du close vendredi."""
        gap_pct  = (current_price - friday_close) / friday_close * 100
        gap_size = abs(current_price - friday_close)

        if gap_size == 0:
            return None

        direction = Direction.SHORT if gap_pct > 0 else Direction.LONG
        tp_fill   = self.cfg.get("tp_fill_pct",  0.60)
        sl_mult   = self.cfg.get("sl_gap_mult",  1.5)
        leverage  = self.cfg.get("leverage",     7)

        if direction == Direction.LONG:
            take_profit = current_price + gap_size * tp_fill
            stop_loss   = current_price - gap_size * sl_mult
        else:
            take_profit = current_price - gap_size * tp_fill
            stop_loss   = current_price + gap_size * sl_mult

        # Sizing basé sur le risque maximum
        capital      = self.risk.get("total_capital_usdc", 10_000)
        alloc        = self.cfg.get("capital_alloc", 0.45)
        max_risk_pct = self.risk.get("max_risk_per_trade_pct", 2.0)

        risk_amount = capital * (max_risk_pct / 100)
        sl_dist     = abs(stop_loss - current_price) / max(current_price, 1e-9)
        size_raw    = risk_amount / max(sl_dist, 0.001)
        size_cap    = capital * alloc * leverage
        size        = min(size_raw, size_cap) * size_multiplier

        # La confiance baisse si le score IA est élevé (ambiguïté weekend)
        confidence = min(abs(gap_pct) / (self.cfg.get("min_gap_pct", 0.02) * 3), 1.0)
        confidence *= max(0.2, 1.0 - ia_score * 0.5)

        signal = TradeSignal(
            pair=self.pair,
            direction=direction,
            entry_price=current_price,
            stop_loss=round(stop_loss, 6),
            take_profit=round(take_profit, 6),
            size_usdc=round(size, 2),
            leverage=leverage,
            strategy="mean_reversion",
            reason=(
                f"MR {reason_suffix}: gap {gap_pct:+.4f}% "
                f"→ fade vers {friday_close:.6f}"
            ),
            confidence=round(confidence, 2),
        )
        logger.info(
            f"[MR {self.pair}] 🎯 {direction.value.upper()} @ {current_price:.6f} "
            f"| Gap {gap_pct:+.3f}% | TP={take_profit:.6f} SL={stop_loss:.6f} "
            f"| ${size:.0f} x{leverage} (mult×{size_multiplier:.0%})"
        )
        return signal

    # ─── Kept for compatibility (used in tests) ───────────────────────────────

    def generate_signal(
        self,
        friday_close: float,
        current_price: float,
        sentiment_score: float = 0.0,
    ) -> Optional[TradeSignal]:
        """Entrée directe sans fenêtre de scan (compatibilité / tests)."""
        return self._build_signal(
            current_price, friday_close, sentiment_score,
            reason_suffix="direct",
        )


# ============================================================
# WEEKEND SENTINEL (nouveau)
# ============================================================

class SentinelStrategy:
    """
    Weekend Sentinel — entre AVANT l'ouverture des marchés.
    
    1. L'IA détecte un événement → T1 (30%) immédiatement
    2. Le prix Hyperliquid confirme → T2 (30%)
    3. Ouverture forex dimanche 23h → T3 (40%)
    
    Kill switch: si en perte après 2h → couper T1
    Sortie en phases: 23h → 08h → 13h CET
    """

    def __init__(self, config: dict, risk_config: dict, progressive_config: dict,
                 kill_config: dict):
        self.sentinel_cfg = config       # SENTINEL dict from config
        self.risk = risk_config
        self.progressive = progressive_config
        self.kill_cfg = kill_config
        self.positions: dict[str, SentinelPosition] = {}

    def generate_tranche1_signals(self, ia_result: dict) -> List[TradeSignal]:
        """
        Génère les signaux T1 (30%) sur signal IA initial.
        Appelé dès que l'IA détecte un événement (samedi ou dimanche).
        """
        signals = []
        direction_str = ia_result.get("direction", "neutral")
        event_type = ia_result.get("event_type", "none")
        score = ia_result.get("score", 0)
        is_extreme = ia_result.get("extreme", False)

        if direction_str == "neutral":
            return signals

        for pair, cfg in self.sentinel_cfg.items():
            # Vérifier le rôle
            role = cfg.get("role", "always")
            if role == "extreme_only" and not is_extreme:
                logger.info(f"[SENT {pair}] Rôle=extreme_only, score={score:.2f} → SKIP")
                continue
            if role == "conditional":
                # Vérifier les mots-clés d'activation
                activation_kw = cfg.get("activation_keywords", [])
                event_desc = ia_result.get("reason", "").lower()
                # Check aussi dans les votes
                all_reasons = " ".join(v.get("reason", "") for v in ia_result.get("votes", []))
                combined = (event_desc + " " + all_reasons).lower()
                if not any(kw in combined for kw in activation_kw):
                    logger.info(f"[SENT {pair}] Conditionnel — pas de catalyseur détecté → SKIP")
                    continue

            # Déterminer la direction
            dir_map = cfg.get("direction_map", {})
            pair_dir_str = dir_map.get(event_type, dir_map.get("geo", "LONG"))
            pair_direction = Direction.LONG if pair_dir_str == "LONG" else Direction.SHORT

            # Sizing T1 (30%)
            capital = self.risk.get("total_capital_usdc", 10000)
            sentinel_reduction = self.risk.get("sentinel_size_reduction", 0.50)
            alloc = cfg.get("alloc_extreme" if is_extreme else "alloc_default", 0.30)
            leverage = cfg.get("leverage", 5)

            t1_pct = self.progressive.get("tranches", [{}])[0].get("pct", 0.30)
            full_size = capital * alloc * sentinel_reduction * leverage
            t1_size = full_size * t1_pct

            # Stop loss
            sl_pct = cfg.get("sl_pct", 0.01)

            signal = TradeSignal(
                pair=pair, direction=pair_direction,
                entry_price=0,  # Sera rempli au moment de l'exécution
                stop_loss=0, take_profit=0,  # Pas de TP fixe — sortie en phases
                size_usdc=round(t1_size, 2), leverage=leverage,
                strategy="sentinel", tranche=1, total_tranches=3,
                reason=f"SENTINEL T1: {event_type} → {pair_dir_str} {pair}",
                confidence=ia_result.get("conviction", 0.5),
                event_type=event_type,
            )

            signals.append(signal)
            logger.info(f"[SENT {pair}] 🚀 T1 signal: {pair_direction.value.upper()} "
                       f"${t1_size:.0f} x{leverage} | event={event_type} | conf={signal.confidence:.2f}")

        return signals

    def generate_tranche2_signals(self, ia_result: dict,
                                   price_confirmed: bool) -> List[TradeSignal]:
        """
        Génère les signaux T2 (30%) quand le prix Hyperliquid confirme.
        """
        if not price_confirmed:
            logger.info("[SENT] Prix ne confirme pas → pas de T2")
            return []

        signals = []
        for pair, pos in self.positions.items():
            if pos.current_tranche < 1:
                continue  # T1 pas encore faite
            if pos.current_tranche >= 2:
                continue  # T2 déjà faite

            cfg = self.sentinel_cfg.get(pair, {})
            capital = self.risk.get("total_capital_usdc", 10000)
            sentinel_reduction = self.risk.get("sentinel_size_reduction", 0.50)
            alloc = cfg.get("alloc_default", 0.30)
            leverage = cfg.get("leverage", 5)

            t2_pct = self.progressive.get("tranches", [{}, {}])[1].get("pct", 0.30)
            full_size = capital * alloc * sentinel_reduction * leverage
            t2_size = full_size * t2_pct

            signal = TradeSignal(
                pair=pair, direction=pos.direction,
                entry_price=0, stop_loss=0, take_profit=0,
                size_usdc=round(t2_size, 2), leverage=leverage,
                strategy="sentinel", tranche=2, total_tranches=3,
                reason=f"SENTINEL T2: prix confirme → renforcement {pair}",
                confidence=0.7,
                event_type=pos.event_type,
            )
            signals.append(signal)
            logger.info(f"[SENT {pair}] 📈 T2 signal: renforce {pos.direction.value.upper()} +${t2_size:.0f}")

        return signals

    def generate_tranche3_signals(self,
                                   current_prices: Optional[dict] = None) -> List[TradeSignal]:
        """
        Génère les signaux T3 (40%) à l'ouverture forex (dimanche 23h).
        Uniquement si T1 est en profit (= la direction est la bonne).
        current_prices : dict {pair: prix_actuel} pour vérifier le P&L de T1.
        """
        signals = []
        for pair, pos in self.positions.items():
            if pos.current_tranche >= 3:
                continue

            # Vérifier que T1 est en profit avant de renforcer
            if current_prices and pos.avg_entry > 0:
                current = current_prices.get(pair)
                if current:
                    if pos.direction == Direction.LONG:
                        t1_pnl_pct = (current - pos.avg_entry) / pos.avg_entry
                    else:
                        t1_pnl_pct = (pos.avg_entry - current) / pos.avg_entry
                    if t1_pnl_pct <= 0:
                        logger.info(
                            f"[SENT {pair}] T3 ignoré — position en perte "
                            f"({t1_pnl_pct*100:+.2f}%) → pas de renforcement"
                        )
                        continue

            cfg = self.sentinel_cfg.get(pair, {})
            capital = self.risk.get("total_capital_usdc", 10000)
            sentinel_reduction = self.risk.get("sentinel_size_reduction", 0.50)
            alloc = cfg.get("alloc_default", 0.30)
            leverage = cfg.get("leverage", 5)

            t3_pct = self.progressive.get("tranches", [{}, {}, {}])[2].get("pct", 0.40)
            full_size = capital * alloc * sentinel_reduction * leverage
            t3_size = full_size * t3_pct

            signal = TradeSignal(
                pair=pair, direction=pos.direction,
                entry_price=0, stop_loss=0, take_profit=0,
                size_usdc=round(t3_size, 2), leverage=leverage,
                strategy="sentinel", tranche=3, total_tranches=3,
                reason=f"SENTINEL T3: ouverture forex → pleine position {pair}",
                confidence=0.8,
                event_type=pos.event_type,
            )
            signals.append(signal)
            logger.info(f"[SENT {pair}] 🔥 T3 signal: full size {pos.direction.value.upper()} +${t3_size:.0f}")

        return signals

    # -----------------------------------------------------------------
    # KILL SWITCH
    # -----------------------------------------------------------------

    def check_kill_switch(self, pair: str, current_price: float,
                          entry_price: float) -> bool:
        """
        Vérifie si le kill switch doit être activé.
        Retourne True si on doit couper la position.
        """
        if not self.kill_cfg.get("enabled"):
            return False

        pos = self.positions.get(pair)
        if not pos or pos.kill_switch_checked:
            return False

        hours_elapsed = (time.time() - pos.entry_timestamp) / 3600
        max_hours = self.kill_cfg.get("max_loss_time_hours", 2)

        if hours_elapsed < max_hours:
            return False  # Pas encore le moment de vérifier

        # Après 2h, vérifier si on est en perte
        if pos.direction == Direction.LONG:
            pnl_pct = (current_price - entry_price) / entry_price
        else:
            pnl_pct = (entry_price - current_price) / entry_price

        max_loss = -self.kill_cfg.get("max_loss_pct", 0.5) / 100

        if pnl_pct < max_loss:
            logger.warning(f"[KILL {pair}] ⚡ Kill switch activé! "
                         f"P&L={pnl_pct*100:+.2f}% après {hours_elapsed:.1f}h → COUPER")
            pos.kill_switch_checked = True
            return True

        pos.kill_switch_checked = True
        logger.info(f"[KILL {pair}] Kill switch check OK — P&L={pnl_pct*100:+.2f}% après {hours_elapsed:.1f}h")
        return False

    # -----------------------------------------------------------------
    # SORTIE EN PHASES
    # -----------------------------------------------------------------

    def get_exit_phase(self, pair: str, target_hour_cet: int) -> Optional[dict]:
        """
        Retourne la phase de sortie correspondant exactement à target_hour_cet,
        uniquement si cette phase n'a pas encore été exécutée.
        """
        cfg = self.sentinel_cfg.get(pair, {})
        phases = cfg.get("exit_phases", [])
        pos = self.positions.get(pair)

        for phase in phases:
            if phase["hour_cet"] == target_hour_cet:
                if pos and target_hour_cet in pos.exit_phases_done:
                    logger.info(f"[SENT {pair}] Phase {target_hour_cet}h déjà exécutée → skip")
                    return None
                return phase
        return None

    def mark_exit_phase_done(self, pair: str, hour_cet: int):
        """Marque une phase de sortie comme exécutée."""
        pos = self.positions.get(pair)
        if pos:
            pos.exit_phases_done.add(hour_cet)

    def register_position(self, pair: str, direction: Direction,
                          event_type: str, tranche: int,
                          size: float, price: float, leverage: int,
                          sl_pct: float):
        """Enregistre ou met à jour une position Sentinel."""
        if pair not in self.positions:
            self.positions[pair] = SentinelPosition(
                pair=pair, direction=direction, event_type=event_type,
                leverage=leverage,
                stop_loss=price * (1 - sl_pct) if direction == Direction.LONG else price * (1 + sl_pct),
                entry_timestamp=time.time(),
            )

        pos = self.positions[pair]

        if tranche == 1:
            pos.tranche1_size = size
            pos.tranche1_price = price
            pos.tranche1_time = datetime.utcnow().isoformat()
        elif tranche == 2:
            pos.tranche2_size = size
            pos.tranche2_price = price
            pos.tranche2_time = datetime.utcnow().isoformat()
        elif tranche == 3:
            pos.tranche3_size = size
            pos.tranche3_price = price
            pos.tranche3_time = datetime.utcnow().isoformat()

        pos.current_tranche = tranche
        pos.total_size = pos.tranche1_size + pos.tranche2_size + pos.tranche3_size

        # Recalculer le prix moyen d'entrée
        sizes = [(pos.tranche1_size, pos.tranche1_price),
                 (pos.tranche2_size, pos.tranche2_price),
                 (pos.tranche3_size, pos.tranche3_price)]
        total = sum(s for s, p in sizes if s > 0)
        if total > 0:
            pos.avg_entry = sum(s * p for s, p in sizes if s > 0) / total

        logger.info(f"[SENT {pair}] Position T{tranche} enregistrée: "
                   f"total=${pos.total_size:.0f} avg_entry={pos.avg_entry:.6f}")
