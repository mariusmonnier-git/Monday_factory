"""
MONDAY FACTORY — Connecteur Hyperliquid
Gère les connexions, les ordres, et la récupération des prix.
"""

import os
import json
import time
import logging
from typing import Optional, Dict, List
from dataclasses import dataclass, field
from datetime import datetime

import requests

logger = logging.getLogger("monday_factory.exchange")


@dataclass
class Position:
    """Position ouverte sur Hyperliquid."""
    pair: str
    direction: str          # "long" ou "short"
    size: float
    entry_price: float
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    leverage: int = 1
    stop_loss: float = 0.0
    take_profit: float = 0.0
    opened_at: str = ""
    order_id: str = ""
    fees_paid_usdc: float = 0.0    # Frais d'entrée déjà déduits
    opened_timestamp: float = 0.0  # Unix timestamp pour calcul funding


@dataclass
class TradeResult:
    """Résultat d'un trade exécuté."""
    pair: str
    direction: str
    entry_price: float
    exit_price: float = 0.0
    size_usdc: float = 0.0
    pnl_usdc: float = 0.0           # P&L brut (hors frais)
    pnl_pct: float = 0.0
    pnl_net_usdc: float = 0.0       # P&L net après tous frais
    strategy: str = ""
    reason_entry: str = ""
    reason_exit: str = ""
    opened_at: str = ""
    closed_at: str = ""
    status: str = "open"     # open, closed, stopped, tp_hit
    # Détail des frais
    fees_entry_usdc: float = 0.0    # Frais taker à l'ouverture
    fees_exit_usdc: float = 0.0     # Frais taker à la clôture
    fees_spread_usdc: float = 0.0   # Coût du spread bid/ask
    fees_slippage_usdc: float = 0.0 # Slippage d'exécution
    fees_funding_usdc: float = 0.0  # Frais de financement cumulés
    total_fees_usdc: float = 0.0    # Somme de tous les frais


class HyperliquidConnector:
    """
    Connecteur pour l'API Hyperliquid.
    Supporte le testnet (paper trading) et le mainnet (live).
    """

    def __init__(self, config: dict):
        self.testnet = config.get("testnet", True)
        self.base_url = (
            config.get("base_url_testnet")
            if self.testnet
            else config.get("base_url_mainnet")
        )
        self.private_key = os.getenv("HYPERLIQUID_PRIVATE_KEY", "")
        self.wallet_address = os.getenv("HYPERLIQUID_WALLET_ADDRESS", "")
        self.positions: Dict[str, Position] = {}
        self.trade_history: List[TradeResult] = []
        self._sdk = None

        # Charger la config des coûts réalistes (frais, spread, slippage, funding)
        from src import config as _cfg
        self._costs: dict = getattr(_cfg, "COSTS", {})

        mode = "TESTNET (paper)" if self.testnet else "🔴 MAINNET (LIVE)"
        logger.info(f"Hyperliquid connecteur initialisé — {mode}")
        logger.info(f"  Base URL: {self.base_url}")

    # -----------------------------------------------------------------
    # CONNEXION SDK
    # -----------------------------------------------------------------

    def connect(self) -> bool:
        """Initialise la connexion au SDK Hyperliquid."""
        try:
            # Essayer d'importer le SDK officiel
            from hyperliquid.info import Info
            from hyperliquid.exchange import Exchange
            from hyperliquid.utils import constants

            base_url = (
                constants.TESTNET_API_URL if self.testnet
                else constants.MAINNET_API_URL
            )

            self._info = Info(base_url, skip_ws=True)
            self._exchange = Exchange(
                wallet=None,  # On configure le wallet séparément
                base_url=base_url,
            )

            logger.info("✅ SDK Hyperliquid connecté")
            return True

        except ImportError:
            logger.warning(
                "SDK hyperliquid-python-sdk non installé. "
                "On utilise l'API REST directement."
            )
            return self._connect_rest()

    def _connect_rest(self) -> bool:
        """Connexion fallback via API REST pure."""
        try:
            resp = requests.post(
                f"{self.base_url}/info",
                json={"type": "meta"},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            logger.info(f"✅ API REST connectée — {len(data.get('universe', []))} marchés")
            return True
        except Exception as e:
            logger.error(f"❌ Connexion échouée: {e}")
            return False

    # -----------------------------------------------------------------
    # RÉCUPÉRATION DES PRIX
    # -----------------------------------------------------------------

    def get_price(self, pair: str) -> Optional[float]:
        """Récupère le prix actuel d'un instrument."""
        try:
            # Mapper les noms de paires vers les tickers Hyperliquid
            ticker = self._map_pair_to_ticker(pair)

            resp = requests.post(
                f"{self.base_url}/info",
                json={"type": "allMids"},
                timeout=10,
            )
            resp.raise_for_status()
            mids = resp.json()

            if ticker in mids:
                price = float(mids[ticker])
                logger.debug(f"Prix {pair} ({ticker}): {price}")
                return price
            else:
                logger.warning(f"Ticker {ticker} non trouvé dans les mids")
                return None

        except Exception as e:
            logger.error(f"Erreur récupération prix {pair}: {e}")
            return None

    def get_friday_close(self, pair: str) -> Optional[float]:
        """
        Récupère le prix de clôture du vendredi.
        Sur Hyperliquid (24/7), on prend le prix à vendredi 22h UTC.
        """
        try:
            ticker = self._map_pair_to_ticker(pair)

            # Récupérer les candles récentes
            resp = requests.post(
                f"{self.base_url}/info",
                json={
                    "type": "candleSnapshot",
                    "req": {
                        "coin": ticker,
                        "interval": "1h",
                        "startTime": int((time.time() - 72 * 3600) * 1000),
                        "endTime": int(time.time() * 1000),
                    },
                },
                timeout=10,
            )
            resp.raise_for_status()
            candles = resp.json()

            if not candles:
                logger.warning(f"Pas de candles pour {pair}")
                return None

            # Trouver la candle du vendredi ~22h UTC
            friday_close = None
            for candle in reversed(candles):
                ts = candle.get("t", 0) / 1000
                dt = datetime.utcfromtimestamp(ts)
                # Vendredi = weekday 4, entre 21h et 23h UTC
                if dt.weekday() == 4 and 21 <= dt.hour <= 23:
                    friday_close = float(candle.get("c", 0))
                    logger.info(f"Friday close {pair}: {friday_close} ({dt})")
                    break

            if friday_close is None:
                # Fallback: prendre la dernière candle de vendredi
                for candle in reversed(candles):
                    ts = candle.get("t", 0) / 1000
                    dt = datetime.utcfromtimestamp(ts)
                    if dt.weekday() == 4:
                        friday_close = float(candle.get("c", 0))
                        logger.info(f"Friday close {pair} (fallback): {friday_close} ({dt})")
                        break

            return friday_close

        except Exception as e:
            logger.error(f"Erreur friday close {pair}: {e}")
            return None

    # -----------------------------------------------------------------
    # PASSAGE D'ORDRES
    # -----------------------------------------------------------------

    def open_position(
        self,
        pair: str,
        direction: str,
        size_usdc: float,
        leverage: int,
        stop_loss: float,
        take_profit: float,
    ) -> Optional[str]:
        """
        Ouvre une position sur Hyperliquid.
        Retourne l'order_id si succès, None sinon.
        """
        ticker = self._map_pair_to_ticker(pair)
        current_price = self.get_price(pair)

        if current_price is None:
            logger.error(f"Impossible d'ouvrir {pair} — prix non disponible")
            return None

        is_buy = direction == "long"

        logger.info(
            f"📤 OUVERTURE {pair}: {'LONG' if is_buy else 'SHORT'} "
            f"${size_usdc:.0f} x{leverage} @ {current_price}"
        )

        try:
            # Calculer la taille en unités de l'asset
            position_value = size_usdc  # En USDC
            asset_size = position_value / current_price

            # Ordre via API REST
            order_payload = {
                "type": "order",
                "orders": [{
                    "a": self._get_asset_index(ticker),  # Asset index
                    "b": is_buy,
                    "p": str(current_price),  # Prix limite (market = prix actuel)
                    "s": str(round(asset_size, 6)),
                    "r": False,  # Reduce only = false
                    "t": {"limit": {"tif": "Ioc"}},  # Immediate or Cancel
                }],
                "grouping": "na",
            }

            # En mode testnet, simuler l'exécution
            if self.testnet:
                order_id = f"paper_{pair}_{int(time.time())}"
                logger.info(f"📝 [PAPER] Ordre simulé: {order_id}")
            else:
                # La signature eth_account n'est pas encore implémentée.
                # Utiliser le SDK officiel hyperliquid-python-sdk si disponible.
                if self._sdk is None:
                    raise NotImplementedError(
                        "Live trading nécessite le SDK hyperliquid-python-sdk avec "
                        "un wallet signé (eth_account). Configurer self._sdk d'abord."
                    )
                order_id = f"live_{pair}_{int(time.time())}"
                logger.info(f"📝 [LIVE] Ordre envoyé via SDK: {order_id}")

            # Calculer les frais d'entrée
            notional = size_usdc * leverage
            entry_fees = self._compute_fees(pair, notional, is_entry=True)
            now_ts = time.time()

            logger.info(
                f"   💸 Frais entrée: taker=${entry_fees['fee_taker']:.2f} "
                f"spread=${entry_fees['fee_spread']:.2f} "
                f"slippage=${entry_fees['fee_slippage']:.2f} "
                f"→ total=${entry_fees['total']:.2f}"
            )

            # Enregistrer la position
            self.positions[pair] = Position(
                pair=pair,
                direction=direction,
                size=size_usdc,
                entry_price=current_price,
                current_price=current_price,
                leverage=leverage,
                stop_loss=stop_loss,
                take_profit=take_profit,
                opened_at=datetime.utcnow().isoformat(),
                order_id=order_id,
                fees_paid_usdc=entry_fees["total"],
                opened_timestamp=now_ts,
            )

            # Démarrer le tracking dans trade_history
            self.trade_history.append(TradeResult(
                pair=pair,
                direction=direction,
                entry_price=current_price,
                size_usdc=size_usdc,
                opened_at=datetime.utcnow().isoformat(),
                status="open",
                fees_entry_usdc=entry_fees["fee_taker"],
                fees_spread_usdc=entry_fees["fee_spread"],
                fees_slippage_usdc=entry_fees["fee_slippage"],
            ))

            return order_id

        except Exception as e:
            logger.error(f"❌ Erreur ouverture {pair}: {e}")
            return None

    def close_position(self, pair: str, reason: str = "manual") -> Optional[TradeResult]:
        """Ferme une position ouverte."""
        if pair not in self.positions:
            logger.warning(f"Pas de position ouverte sur {pair}")
            return None

        pos = self.positions[pair]
        current_price = self.get_price(pair) or pos.current_price

        # Calculer le P&L
        if pos.direction == "long":
            pnl_pct = (current_price - pos.entry_price) / pos.entry_price * 100
        else:
            pnl_pct = (pos.entry_price - current_price) / pos.entry_price * 100

        pnl_usdc = pos.size * (pnl_pct / 100) * pos.leverage

        # Calculer les frais de sortie + funding
        notional = pos.size * pos.leverage
        exit_fees = self._compute_fees(pair, notional, is_entry=False)
        funding = self._compute_funding(pair, pos.size, pos.opened_timestamp)
        total_fees = pos.fees_paid_usdc + exit_fees["total"] + funding
        pnl_net = pnl_usdc - total_fees

        logger.info(
            f"📥 FERMETURE {pair}: {reason} @ {current_price} "
            f"| P&L brut: ${pnl_usdc:+.2f} ({pnl_pct:+.2f}%)"
            f" | Frais: ${total_fees:.2f} | P&L net: ${pnl_net:+.2f}"
        )

        # Mettre à jour le trade history
        result = TradeResult(
            pair=pair,
            direction=pos.direction,
            entry_price=pos.entry_price,
            exit_price=current_price,
            size_usdc=pos.size,
            pnl_usdc=round(pnl_usdc, 2),
            pnl_pct=round(pnl_pct, 4),
            pnl_net_usdc=round(pnl_net, 2),
            reason_exit=reason,
            opened_at=pos.opened_at,
            closed_at=datetime.utcnow().isoformat(),
            status="closed",
            fees_entry_usdc=round(pos.fees_paid_usdc, 4),
            fees_exit_usdc=exit_fees["fee_taker"],
            fees_spread_usdc=exit_fees["fee_spread"],
            fees_slippage_usdc=exit_fees["fee_slippage"],
            fees_funding_usdc=round(funding, 4),
            total_fees_usdc=round(total_fees, 4),
        )

        # Supprimer la position
        del self.positions[pair]

        return result

    # -----------------------------------------------------------------
    # MONITORING DES POSITIONS
    # -----------------------------------------------------------------

    def check_stops_and_targets(self) -> List[TradeResult]:
        """Vérifie les SL et TP de toutes les positions ouvertes."""
        closed_trades = []

        for pair in list(self.positions.keys()):
            pos = self.positions[pair]
            current_price = self.get_price(pair)

            if current_price is None:
                continue

            pos.current_price = current_price

            # Calculer le P&L non réalisé
            if pos.direction == "long":
                pos.unrealized_pnl = (current_price - pos.entry_price) / pos.entry_price * pos.size * pos.leverage
            else:
                pos.unrealized_pnl = (pos.entry_price - current_price) / pos.entry_price * pos.size * pos.leverage

            # Vérifier Stop Loss
            if pos.direction == "long" and current_price <= pos.stop_loss:
                result = self.close_position(pair, reason="🔴 STOP LOSS")
                if result:
                    result.status = "stopped"
                    closed_trades.append(result)

            elif pos.direction == "short" and current_price >= pos.stop_loss:
                result = self.close_position(pair, reason="🔴 STOP LOSS")
                if result:
                    result.status = "stopped"
                    closed_trades.append(result)

            # Vérifier Take Profit
            elif pos.direction == "long" and current_price >= pos.take_profit:
                result = self.close_position(pair, reason="🟢 TAKE PROFIT")
                if result:
                    result.status = "tp_hit"
                    closed_trades.append(result)

            elif pos.direction == "short" and current_price <= pos.take_profit:
                result = self.close_position(pair, reason="🟢 TAKE PROFIT")
                if result:
                    result.status = "tp_hit"
                    closed_trades.append(result)

        return closed_trades

    def close_position_partial(self, pair: str, pct: float,
                               reason: str = "manual") -> Optional[TradeResult]:
        """
        Ferme un pourcentage d'une position ouverte.
        pct : fraction entre 0.0 et 1.0 (ex: 0.30 pour 30%).
        Si la taille résiduelle tombe sous 0.01 USDC la position est supprimée.
        Retourne un TradeResult représentant la portion fermée.
        """
        if pair not in self.positions:
            logger.warning(f"Pas de position ouverte sur {pair}")
            return None

        pct = max(0.0, min(1.0, pct))
        pos = self.positions[pair]
        current_price = self.get_price(pair) or pos.current_price
        close_size = pos.size * pct

        if pos.direction == "long":
            pnl_pct = (current_price - pos.entry_price) / pos.entry_price * 100
        else:
            pnl_pct = (pos.entry_price - current_price) / pos.entry_price * 100

        pnl_usdc = close_size * (pnl_pct / 100) * pos.leverage

        # Frais proportionnels à la fraction fermée
        notional_closed = close_size * pos.leverage
        exit_fees = self._compute_fees(pair, notional_closed, is_entry=False)
        # Funding prorata de la fraction fermée
        funding = self._compute_funding(pair, close_size, pos.opened_timestamp)
        # Frais d'entrée proportionnels à la fraction fermée
        entry_fees_pro = pos.fees_paid_usdc * pct
        total_fees = entry_fees_pro + exit_fees["total"] + funding
        pnl_net = pnl_usdc - total_fees

        logger.info(
            f"📥 FERMETURE PARTIELLE {pair} ({pct:.0%}): {reason} @ {current_price} "
            f"| Taille: ${close_size:.0f} | P&L brut: ${pnl_usdc:+.2f} ({pnl_pct:+.2f}%)"
            f" | Frais: ${total_fees:.2f} | P&L net: ${pnl_net:+.2f}"
        )

        result = TradeResult(
            pair=pair,
            direction=pos.direction,
            entry_price=pos.entry_price,
            exit_price=current_price,
            size_usdc=round(close_size, 2),
            pnl_usdc=round(pnl_usdc, 2),
            pnl_pct=round(pnl_pct, 4),
            pnl_net_usdc=round(pnl_net, 2),
            reason_exit=reason,
            opened_at=pos.opened_at,
            closed_at=datetime.utcnow().isoformat(),
            status="closed",
            fees_entry_usdc=round(entry_fees_pro, 4),
            fees_exit_usdc=exit_fees["fee_taker"],
            fees_spread_usdc=exit_fees["fee_spread"],
            fees_slippage_usdc=exit_fees["fee_slippage"],
            fees_funding_usdc=round(funding, 4),
            total_fees_usdc=round(total_fees, 4),
        )

        # Réduire la position (frais d'entrée déjà déduits pro-rata)
        pos.size -= close_size
        pos.fees_paid_usdc -= entry_fees_pro
        if pos.size <= 0.01:
            del self.positions[pair]

        return result

    def close_all(self, reason: str = "fin de session") -> List[TradeResult]:
        """Ferme toutes les positions ouvertes."""
        results = []
        for pair in list(self.positions.keys()):
            result = self.close_position(pair, reason=reason)
            if result:
                results.append(result)
        return results

    # -----------------------------------------------------------------
    # UTILITAIRES COÛTS / FRAIS
    # -----------------------------------------------------------------

    def _is_weekend(self) -> bool:
        """Retourne True si on est dans la fenêtre weekend CME (ven 22h UTC → dim 23h UTC)."""
        now = datetime.utcnow()
        wd = now.weekday()   # 0=Lun … 4=Ven, 5=Sam, 6=Dim
        if wd == 4 and now.hour >= 22:
            return True
        if wd == 5:
            return True
        if wd == 6 and now.hour < 23:
            return True
        return False

    def _compute_fees(
        self,
        pair: str,
        notional_usdc: float,
        is_entry: bool,
    ) -> dict:
        """
        Calcule tous les frais pour un ordre (entrée ou sortie).

        Retourne un dict :
          {
            "fee_taker":    float,   # Frais exchange (taker)
            "fee_spread":   float,   # Coût spread bid/ask
            "fee_slippage": float,   # Slippage estimé
            "total":        float,   # Somme
          }

        Note : le funding est calculé séparément à la clôture car il dépend
        du temps de détention.
        """
        c = self._costs

        # Taux taker (toujours taker en paper : ordres IoC)
        taker_fee = notional_usdc * c.get("taker_fee_pct", 0.00050)

        # Spread : demi-spread par côté (on paie le spread à l'ouverture ET à la fermeture)
        spread_normal = c.get("spread_normal", {})
        spread_frac = spread_normal.get(pair, 0.0003)  # Default 30 bps si paire inconnue
        weekend_mult = c.get("spread_weekend_multiplier", 4.0) if self._is_weekend() else 1.0
        # On paye le demi-spread par ordre (bid/ask = 2x demi-spread → chaque côté paie la moitié)
        fee_spread = notional_usdc * (spread_frac * weekend_mult) / 2.0

        # Slippage
        if self._is_weekend():
            slip_bps = c.get("slippage_weekend_bps", 5)
        else:
            slip_bps = c.get("slippage_weekday_bps", 2)
        fee_slip = notional_usdc * (slip_bps / 10_000)

        total = taker_fee + fee_spread + fee_slip
        return {
            "fee_taker":    round(taker_fee, 4),
            "fee_spread":   round(fee_spread, 4),
            "fee_slippage": round(fee_slip, 4),
            "total":        round(total, 4),
        }

    def _compute_funding(self, pair: str, position_usdc: float, opened_ts: float) -> float:
        """
        Calcule les frais de financement cumulés depuis l'ouverture de la position.
        Hyperliquid facture le funding toutes les 8h.
        On utilise le taux estimé dans COSTS['funding_rate_per_8h'].
        """
        if opened_ts <= 0:
            return 0.0
        hours_held = (time.time() - opened_ts) / 3600.0
        periods_8h = hours_held / 8.0
        rate = self._costs.get("funding_rate_per_8h", 0.0001)
        return round(position_usdc * rate * periods_8h, 4)

    # -----------------------------------------------------------------
    # UTILITAIRES
    # -----------------------------------------------------------------

    def _map_pair_to_ticker(self, pair: str) -> str:
        """Mappe le nom de paire vers le ticker Hyperliquid."""
        mapping = {
            "JPY/USDC": "JPY",
            "EUR/USDC": "EUR",
            "GBP/USDC": "GBP",
            "CHF/USDC": "CHF",
            "XYZ100": "XYZ100",
            "GOLD": "GOLD",
            "US500": "US500",
        }
        return mapping.get(pair, pair.replace("/USDC", ""))

    def _get_asset_index(self, ticker: str) -> int:
        """Récupère l'index de l'asset sur Hyperliquid."""
        try:
            resp = requests.post(
                f"{self.base_url}/info",
                json={"type": "meta"},
                timeout=10,
            )
            resp.raise_for_status()
            meta = resp.json()
            for i, asset in enumerate(meta.get("universe", [])):
                if asset.get("name") == ticker:
                    return i
            return -1
        except Exception:
            return -1

    def get_price_hours_ago(self, pair: str, hours: int = 4) -> Optional[float]:
        """Récupère le prix d'il y a X heures (pour confirmation Sentinel)."""
        try:
            ticker = self._map_pair_to_ticker(pair)
            now_ts = int(time.time() * 1000)
            start_ts = now_ts - hours * 3600 * 1000

            resp = requests.post(f"{self.base_url}/info", json={
                "type": "candleSnapshot",
                "req": {"coin": ticker, "interval": "1h",
                        "startTime": start_ts, "endTime": now_ts},
            }, timeout=10)
            resp.raise_for_status()
            candles = resp.json()
            if candles:
                return float(candles[0].get("o", 0))  # Open de la première candle
            return None
        except Exception as e:
            logger.error(f"Erreur prix historique {pair}: {e}")
            return None

    def get_recent_volume(self, pair: str, hours: int = 4) -> float:
        """Récupère le volume des X dernières heures."""
        try:
            ticker = self._map_pair_to_ticker(pair)
            now_ts = int(time.time() * 1000)
            start_ts = now_ts - hours * 3600 * 1000

            resp = requests.post(f"{self.base_url}/info", json={
                "type": "candleSnapshot",
                "req": {"coin": ticker, "interval": "1h",
                        "startTime": start_ts, "endTime": now_ts},
            }, timeout=10)
            resp.raise_for_status()
            candles = resp.json()
            return sum(float(c.get("v", 0)) for c in candles) if candles else 0.0
        except Exception as e:
            logger.error(f"Erreur volume {pair}: {e}")
            return 0.0

    def get_funding_rate(self, pair: str) -> Optional[float]:
        """
        Récupère le funding rate actuel pour un instrument via metaAndAssetCtxs.
        Retourne le taux par 8h (positif = longs paient, négatif = shorts paient).
        """
        try:
            ticker = self._map_pair_to_ticker(pair)
            resp = requests.post(
                f"{self.base_url}/info",
                json={"type": "metaAndAssetCtxs"},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()

            # data = [meta_dict, [asset_ctx_0, asset_ctx_1, ...]]
            if not isinstance(data, list) or len(data) < 2:
                return None

            meta = data[0]
            asset_ctxs = data[1]
            universe = meta.get("universe", [])

            for i, asset in enumerate(universe):
                if asset.get("name") == ticker and i < len(asset_ctxs):
                    ctx = asset_ctxs[i]
                    funding_str = ctx.get("funding", "0")
                    rate = float(funding_str)
                    logger.debug(f"Funding rate {pair} ({ticker}): {rate:.6f}")
                    return rate

            logger.warning(f"Funding rate non trouvé pour {pair} ({ticker})")
            return None

        except Exception as e:
            logger.error(f"Erreur funding rate {pair}: {e}")
            return None

    def get_all_funding_rates(self) -> Dict[str, float]:
        """
        Récupère tous les funding rates en un seul appel API.
        Retourne {pair: rate} pour les paires connues.
        """
        try:
            resp = requests.post(
                f"{self.base_url}/info",
                json={"type": "metaAndAssetCtxs"},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()

            if not isinstance(data, list) or len(data) < 2:
                return {}

            meta = data[0]
            asset_ctxs = data[1]
            universe = meta.get("universe", [])

            # Inverser le mapping ticker → pair
            reverse_map = {v: k for k, v in {
                "JPY/USDC": "JPY", "EUR/USDC": "EUR",
                "GOLD": "GOLD", "CL-USDC": "CL-USDC",
            }.items()}

            rates = {}
            for i, asset in enumerate(universe):
                name = asset.get("name", "")
                if name in reverse_map and i < len(asset_ctxs):
                    ctx = asset_ctxs[i]
                    rate = float(ctx.get("funding", "0"))
                    rates[reverse_map[name]] = rate

            return rates

        except Exception as e:
            logger.error(f"Erreur récupération funding rates: {e}")
            return {}

    def get_recent_prices(self, pair: str, minutes: int = 30) -> List[float]:
        """
        Récupère les prix close des N dernières minutes via candles 1min.
        Utilisé pour la détection d'accélération/décélération.
        """
        try:
            ticker = self._map_pair_to_ticker(pair)
            now_ts = int(time.time() * 1000)
            start_ts = now_ts - minutes * 60 * 1000

            resp = requests.post(f"{self.base_url}/info", json={
                "type": "candleSnapshot",
                "req": {"coin": ticker, "interval": "1m",
                        "startTime": start_ts, "endTime": now_ts},
            }, timeout=10)
            resp.raise_for_status()
            candles = resp.json()

            if not candles:
                return []

            prices = [float(c.get("c", 0)) for c in candles if float(c.get("c", 0)) > 0]
            return prices

        except Exception as e:
            logger.error(f"Erreur prix récents {pair}: {e}")
            return []

    def get_average_weekend_volume(self, pair: str) -> float:
        """Estime le volume moyen weekend (pour comparer)."""
        # Heuristique: volume weekend = ~5% du volume weekday
        weekday_vol = self.get_recent_volume(pair, hours=24)
        return weekday_vol * 0.05

    def get_account_balance(self) -> float:
        """Récupère le solde du compte en USDC."""
        try:
            resp = requests.post(
                f"{self.base_url}/info",
                json={
                    "type": "clearinghouseState",
                    "user": self.wallet_address,
                },
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            balance = float(data.get("marginSummary", {}).get("accountValue", 0))
            return balance
        except Exception as e:
            logger.error(f"Erreur récupération balance: {e}")
            return 0.0

    def get_open_positions_summary(self) -> str:
        """Retourne un résumé des positions ouvertes."""
        if not self.positions:
            return "Aucune position ouverte"

        lines = []
        total_pnl = 0
        for pair, pos in self.positions.items():
            total_pnl += pos.unrealized_pnl
            emoji = "🟢" if pos.unrealized_pnl >= 0 else "🔴"
            lines.append(
                f"  {emoji} {pair}: {pos.direction.upper()} ${pos.size:.0f} x{pos.leverage} "
                f"| Entry={pos.entry_price:.6f} Now={pos.current_price:.6f} "
                f"| P&L=${pos.unrealized_pnl:+.2f}"
            )

        lines.append(f"  {'='*50}")
        lines.append(f"  TOTAL P&L non réalisé: ${total_pnl:+.2f}")
        return "\n".join(lines)
