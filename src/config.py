"""
🏭 MONDAY FACTORY v2 — Configuration
Dual Mode: Mean Reversion (calme) + Weekend Sentinel (agité)
Double confirmation: IA news + prix Hyperliquid
"""

import os

# =============================================================================
# MODE CALME → MEAN REVERSION (EUR + JPY uniquement)
# =============================================================================

MEAN_REVERSION = {
    # ── JPY/USDC ──────────────────────────────────────────────────────────────
    # Session asiatique 01h-03h CET : drift en faible liquidité
    # Ouverture Europe 08h-11h CET : retour vers le close vendredi
    "JPY/USDC": {
        # Fenêtre d'entrée : scanner le meilleur prix entre 01h et 03h CET
        "entry_window_start_hour": 1,   # Début scan 01h CET
        "entry_window_end_hour":   3,   # Fin scan  03h CET (last-chance entry)
        "entry_scan_interval_min": 5,   # Vérification prix toutes les 5 min
        "reversal_threshold_pct":  0.20,# Entrer quand le prix recule de 20% du pic
        # Fenêtre de sortie : 08h-11h CET (ouverture Europe)
        "exit_window_start_hour":  8,   # Commencer à surveiller les sorties
        "exit_window_max_hour":    11,  # Force close si toujours ouvert
        # Paramètres de signal
        "min_gap_pct":   0.03,          # Gap minimum pour entrer (0.03%)
        "tp_fill_pct":   0.65,          # TP quand 65% du gap comblé
        "sl_gap_mult":   1.5,           # SL = 1.5x le gap initial
        "leverage":      7,
        "capital_alloc": 0.55,          # 55% du capital alloué MR
        # Gate : ne pas entrer si gros événement weekend détecté
        "gate_on_sentinel": True,
    },
    # ── EUR/USDC ─────────────────────────────────────────────────────────────
    # EUR dérive surtout en fin de session asiatique (03h-06h CET)
    # London open 08h-09h CET ramène à l'équilibre
    "EUR/USDC": {
        "entry_window_start_hour": 3,
        "entry_window_end_hour":   6,
        "entry_scan_interval_min": 5,
        "reversal_threshold_pct":  0.20,
        "exit_window_start_hour":  8,
        "exit_window_max_hour":    11,
        "min_gap_pct":   0.02,
        "tp_fill_pct":   0.60,
        "sl_gap_mult":   1.5,
        "leverage":      7,
        "capital_alloc": 0.45,
        "gate_on_sentinel": True,
    },
}

# =============================================================================
# MODE AGITÉ → WEEKEND SENTINEL
# Chaque instrument a un rôle précis selon le type d'événement
# =============================================================================

SENTINEL = {
    "GOLD": {
        "role": "always",            # Toujours actif en Sentinel
        "leverage": 5,
        "alloc_default": 0.40,       # 40% en géopolitique
        "alloc_extreme": 0.45,       # 45% si score > 0.85
        "sl_pct": 0.01,             # Stop loss 1%
        "exit_phases": [             # Sortie en 3 phases
            {"hour_cet": 23, "pct": 0.30, "label": "Ouverture forex"},
            {"hour_cet": 9,  "pct": 0.30, "label": "Ouverture Londres"},
            {"hour_cet": 13, "pct": 0.40, "label": "Pic digestion"},
        ],
        # Direction par type d'événement
        "direction_map": {
            "geo": "LONG",           # Guerre/crise → or monte
            "macro_hawkish": "SHORT", # Fed hawkish → or baisse
            "macro_dovish": "LONG",  # Fed dovish → or monte
            "risk_off": "LONG",      # Crise financière → or monte
            "risk_on": "SHORT",      # Bonne nouvelle → or baisse
        },
    },
    "JPY/USDC": {
        "role": "always",            # Toujours actif en Sentinel
        "leverage": 5,               # Réduit vs MR (liquidité weekend)
        "alloc_default": 0.30,
        "alloc_extreme": 0.35,
        "sl_pct": 0.008,            # SL 0.8%
        "exit_phases": [
            {"hour_cet": 23, "pct": 0.30, "label": "Ouverture forex"},
            {"hour_cet": 9,  "pct": 0.30, "label": "Ouverture Londres"},
            {"hour_cet": 13, "pct": 0.40, "label": "Pic digestion"},
        ],
        "direction_map": {
            "geo": "LONG",           # Crise → yen refuge monte
            "macro_hawkish": "SHORT", # Fed hawk → dollar fort → yen baisse
            "macro_dovish": "LONG",
            "risk_off": "LONG",
            "risk_on": "SHORT",
            "boj_hawk": "LONG",      # BoJ hausse taux → yen explose
        },
    },
    "CL-USDC": {
        "role": "conditional",       # Actif UNIQUEMENT si catalyseur énergie
        "leverage": 3,
        "alloc_default": 0.25,
        "alloc_extreme": 0.30,
        "sl_pct": 0.02,             # SL 2% (très volatile)
        "exit_phases": [             # Sortie plus rapide
            {"hour_cet": 0,  "pct": 0.50, "label": "Ouverture NYMEX"},
            {"hour_cet": 9,  "pct": 0.50, "label": "Session EU"},
        ],
        "direction_map": {
            "geo_mideast": "LONG",   # Moyen-Orient → pétrole monte
            "opec_cut": "LONG",      # OPEC coupe → monte
            "opec_hike": "SHORT",    # OPEC augmente → baisse
        },
        # Mots-clés qui activent le pétrole
        "activation_keywords": [
            "iran", "opec", "oil", "hormuz", "pipeline", "houthi",
            "strait", "tanker", "barrel", "crude", "pétrole", "sanctions energy",
            "saudi", "iraq", "libya", "embargo oil", "refinery",
        ],
    },
    "EUR/USDC": {
        "role": "extreme_only",      # Actif UNIQUEMENT si score > 0.85
        "leverage": 7,
        "alloc_default": 0.0,        # 0% normalement
        "alloc_extreme": 0.10,       # 10% en renfort extrême
        "sl_pct": 0.007,
        "exit_phases": [
            {"hour_cet": 23, "pct": 0.30, "label": "Ouverture forex"},
            {"hour_cet": 9,  "pct": 0.30, "label": "Ouverture Londres"},
            {"hour_cet": 13, "pct": 0.40, "label": "Pic digestion"},
        ],
        "direction_map": {
            "geo": "SHORT",          # Crise → fuite vers dollar → EUR baisse
            "macro_hawkish": "SHORT",
            "macro_dovish": "LONG",
            "risk_off": "SHORT",
            "risk_on": "LONG",
        },
    },
}


# =============================================================================
# FILTRE IA v2 — Double confirmation
# =============================================================================

SENTIMENT_V2 = {
    # --- Multi-modèle (vote pondéré) ---
    # Poids normalisés dynamiquement selon les voters actifs.
    # Si Claude + GPT absents (pas de clés API) :
    #   local (0.30) + keywords (0.15) → normalisé → local pèse 67%, keywords 33%
    # ── Voters IA (6 au total) ────────────────────────────────────────────────
    # Poids normalisés dynamiquement : si un voter est absent (pas de clé API,
    # modèle non installé), son poids est redistribué aux voters actifs.
    # Sans API → finbert+phi3+local+keywords couvrent 100% du vote.
    "models": {
        # ── Modèles cloud (optionnels — nécessitent clés API) ────────────────
        "claude": {
            "enabled": True,
            "model":   "claude-sonnet-4-5",
            "weight":  0.20,          # Réduit pour laisser place aux modèles locaux
        },
        "gpt": {
            "enabled": True,
            "model":   "gpt-4o-mini",
            "weight":  0.10,
        },
        # ── Modèles locaux spécialisés (recommandés) ─────────────────────────
        "finbert": {
            "enabled": True,          # Sentiment financier (ProsusAI/finbert ~440 MB)
            "weight":  0.25,          # Fort sur Fed/ECB/résultats
        },
        "phi3": {
            "enabled": True,          # Raisonnement LLM local (Phi-3-mini-Q4 ~2.3 GB)
            "weight":  0.25,          # Fort sur géopolitique + événements complexes
        },
        # ── Modèles de base (toujours actifs) ────────────────────────────────
        "local": {
            "enabled": True,          # TF-IDF + SGD (local_model.py) ~25 MB
            "weight":  0.12,          # Self-learning via CSV history
        },
        "keywords": {
            "enabled": True,          # Règles déterministes — filet de sécurité
            "weight":  0.08,
        },
    },

    # --- Seuils de décision ---
    "thresholds": {
        "sentinel_min": 0.70,        # Score > 0.70 → Sentinel
        "mr_max": 0.45,              # Score < 0.45 → MR
        # Entre 0.45 et 0.70 → SKIP (zone grise)
        "extreme": 0.85,             # Score > 0.85 → EUR en renfort
    },

    # --- Confirmation par le prix Hyperliquid ---
    "price_confirmation": {
        "enabled": True,
        "min_move_pct": 0.15,        # Le prix doit bouger d'au moins 0.15%
        "min_volume_mult": 3.0,      # Volume doit être 3x le volume normal weekend
        "confirmation_window_hours": 2, # Fenêtre de 2h pour confirmer
        "weight_boost": 0.15,        # Si prix confirme, ajouter 0.15 au score
        "weight_penalty": -0.20,     # Si prix diverge, retirer 0.20 du score
    },

    # --- Fiabilité des sources ---
    "source_reliability": {
        "tier1": {  # Reuters, Bloomberg, AP, officiel gov
            "keywords": ["reuters", "bloomberg", "associated press", "ap news",
                        "official statement", "white house", "pentagon", "ecb.europa",
                        "boj.or.jp", "federal reserve"],
            "weight": 1.0,
        },
        "tier2": {  # Grands médias
            "keywords": ["nytimes", "wsj", "ft.com", "cnbc", "bbc",
                        "guardian", "economist"],
            "weight": 0.75,
        },
        "tier3": {  # Médias crypto/finance
            "keywords": ["coindesk", "cointelegraph", "zerohedge", "forexlive"],
            "weight": 0.50,
        },
        "tier4": {  # Sources non vérifiées
            "keywords": [],  # Tout le reste
            "weight": 0.25,
        },
    },

    # --- Mots-clés par catégorie ---
    "keywords_geo": [
        "war", "strike", "bomb", "missile", "attack", "invasion",
        "sanctions", "military", "troops", "conflict", "escalation",
        "assassination", "coup", "blockade", "embargo", "nuclear",
        "guerre", "frappe", "bombardement", "conflit", "invasion",
    ],
    # Mots-clés distinctifs hawkish (risk_off) vs dovish (risk_on)
    "keywords_macro_hawkish": [
        "rate hike", "hawkish", "tightening", "CPI surprise", "NFP shock",
        "inflation surge", "tariff", "trade war", "default", "downgrade",
        "bank run", "flash crash", "contagion", "systemic risk",
    ],
    "keywords_macro_dovish": [
        "rate cut", "dovish", "easing", "QE", "stimulus",
        "emergency cut", "recession", "depression", "pivot",
        "rate cut expectations", "quantitative easing",
    ],
    # Gardé pour rétrocompatibilité
    "keywords_macro": [
        "rate cut", "rate hike", "FOMC", "Fed", "ECB", "BOJ", "BOE",
        "intervention", "emergency meeting", "CPI surprise", "NFP shock",
        "default", "downgrade", "bank run", "recession", "depression",
        "tariff", "trade war", "OPEC",
    ],

    "news_scan_interval_minutes": 15,  # Scanner toutes les 15 min le weekend
    "lookback_hours": 48,
}


# =============================================================================
# ENTRÉE PROGRESSIVE
# =============================================================================

PROGRESSIVE_ENTRY = {
    "enabled": True,
    "tranches": [
        {"pct": 0.30, "trigger": "ia_signal",        "label": "Signal IA initial"},
        {"pct": 0.30, "trigger": "price_confirm",     "label": "Prix Hyperliquid confirme"},
        {"pct": 0.40, "trigger": "forex_open",         "label": "Ouverture forex 23h"},
    ],
}


# =============================================================================
# KILL SWITCH — Protection contre les erreurs
# =============================================================================

KILL_SWITCH = {
    "enabled": True,
    "max_loss_time_hours": 2,        # Si en perte après 2h → couper
    "max_loss_pct": 0.5,             # Seuil: -0.5% sur la position
    "max_daily_loss_pct": 5.0,       # Si -5% du capital dans la journée → stop total
    "max_weekend_positions": 2,       # Max 2 positions Sentinel simultanées
}


# =============================================================================
# MÉMOIRE DES ÉVÉNEMENTS
# =============================================================================

EVENT_MEMORY = {
    "enabled": True,
    "database_file": "data/event_memory.json",
    "min_events_for_calibration": 5,  # Minimum 5 événements similaires pour calibrer
}


# =============================================================================
# GESTION DU RISQUE GLOBALE
# =============================================================================

RISK = {
    "total_capital_usdc": 10000,
    "max_risk_per_trade_pct": 2.0,
    "sentinel_size_reduction": 0.50,  # Positions Sentinel = 50% de la taille normale
    "max_total_leverage": 20,
}


# =============================================================================
# COÛTS RÉALISTES
# =============================================================================

COSTS = {
    # ── Frais Hyperliquid (tier volume 100k$+) ────────────────────────────────
    # Standard : taker 0.05% / maker 0.02% — Tier 100k+ : taker 0.035% / maker -0.002%
    "taker_fee_pct":  0.00035,   # 0.035% taker (tier 100k$ volume)
    "maker_fee_pct": -0.00002,   # -0.002% maker rebate (limit orders)

    # ── Spread bid/ask par instrument (en fraction du prix) ───────────────────
    "spread_normal": {
        "GOLD":     0.0003,    # ~30 bps (métal, spread élevé)
        "JPY/USDC": 0.0002,    # ~20 bps
        "CL-USDC":  0.0005,    # ~50 bps (pétrole, très large)
        "EUR/USDC": 0.00015,   # ~15 bps (forex majeur, plus liquide)
    },
    "spread_weekend_multiplier": 4.0,   # Spread x4 le weekend (liquidité réduite)

    # ── Slippage d'exécution (en bps) ─────────────────────────────────────────
    "slippage_weekend_bps": 5,          # 5 bps à l'entrée (weekend, marché fin)
    "slippage_weekday_bps": 2,          # 2 bps à la sortie (weekday, ouverture forex)

    # ── Financement (Hyperliquid perps) ───────────────────────────────────────
    "funding_rate_per_8h": 0.0001,      # 0.01% par 8h (1 bps/8h, estimé neutre)
}


# =============================================================================
# CONNEXIONS
# =============================================================================

HYPERLIQUID = {
    "testnet": True,
    "base_url_mainnet": "https://api.hyperliquid.xyz",
    "base_url_testnet": "https://api.hyperliquid-testnet.xyz",
}

NOTIFICATIONS = {
    "enabled": bool(os.getenv("TELEGRAM_BOT_TOKEN", "")),
    "telegram_bot_token": os.getenv("TELEGRAM_BOT_TOKEN", ""),
    "telegram_chat_id": os.getenv("TELEGRAM_CHAT_ID", ""),
}

LOGGING = {
    "level": "INFO",
    "file": "data/monday_factory.log",
    "console": True,
}

SCHEDULE = {
    "timezone": "Europe/Paris",
    "trading_day": 0,               # Lundi
    "sentinel_start": "friday_23",
    "sentinel_end": "monday_14",
    "mr_window": "monday_01_11",
    "force_close_hour": 22,
}

# =============================================================================
# DÉTECTION ACCÉLÉRATION / DÉCÉLÉRATION
# =============================================================================
# Évite d'entrer pendant que le prix accélère encore dans la mauvaise direction.
# Le bot attend que le mouvement décélère avant d'entrer en Mean Reversion.

ACCELERATION = {
    "enabled": True,
    "lookback_readings": 5,         # Nombre de lectures de prix pour calculer la vélocité
    "reading_interval_sec": 60,     # Intervalle entre chaque lecture (1 min)
    "decel_ratio": 0.30,            # Le prix doit décélérer de 30% vs pic de vélocité
    "block_on_accel": True,         # Bloquer l'entrée si le prix accélère encore
    "min_readings": 3,              # Minimum de lectures avant de juger
}


# =============================================================================
# MONITORING FUNDING RATE EN TEMPS RÉEL
# =============================================================================
# Surveille les funding rates pendant le weekend pour confirmer le déséquilibre.
# Un funding extrême = le marché est surchargé d'un côté → signal de retournement.

FUNDING_MONITOR = {
    "enabled": True,
    "check_interval_minutes": 10,       # Vérifier toutes les 10 min pendant le weekend
    "extreme_rate_threshold": 0.0005,   # 0.05% par 8h = funding extrême
    "signal_boost": 0.10,               # Bonus au score IA si le funding confirme la direction
    "log_all_rates": True,              # Logger tous les funding rates (debug)
}


# =============================================================================
# DRAWDOWN HEBDOMADAIRE / MENSUEL
# =============================================================================
# Garde-fous supplémentaires pour éviter les séries de pertes.

DRAWDOWN_LIMITS = {
    "enabled": False,  # Désactivé en dry run — activer seulement en live
    "weekly_max_loss_pct": 3.0,         # -3% du capital sur la semaine → pause 1 semaine
    "monthly_max_loss_pct": 6.0,        # -6% du capital sur le mois → pause 2 semaines
    "state_file": "data/drawdown_state.json",  # Fichier de persistance
}


# =============================================================================
# MODÈLE IA LOCAL
# =============================================================================

LOCAL_MODEL = {
    "enabled":    True,
    "model_dir":  "data/models",    # Répertoire de persistance du modèle (pkl, json)
    "max_ram_mb": 300,              # Budget RAM indicatif (TF-IDF ~25 MB)
    "retrain_on_cycle_end": True,   # Auto-retraining depuis CSV history après chaque cycle
    "min_real_examples_for_primary": 20,
}


# =============================================================================
# MODÈLES IA LOCAUX AVANCÉS
# =============================================================================

# FinBERT — sentiment financier pré-entraîné (~440 MB RAM)
# pip install transformers torch
# Téléchargement automatique au 1er run (~440 MB depuis HuggingFace)
FINBERT_MODEL = {
    "enabled":   True,
    "model_dir": "data/models",    # Cache HuggingFace (géré par transformers)
}

# Phi-3-mini-Q4 — LLM local (~2.5 GB RAM)
# pip install llama-cpp-python huggingface_hub
# Le GGUF est téléchargé automatiquement au 1er run (~2.3 GB)
# Total stack IA locale : FinBERT (440 MB) + Phi-3 (2.5 GB) + local (25 MB) ≈ 3 GB
PHI3_MODEL = {
    "enabled":   True,
    "model_dir": "data/models",    # Dossier où stocker le fichier GGUF
}


# =============================================================================
# HISTORIQUE CSV
# =============================================================================

CSV_HISTORY = {
    "enabled":  True,
    "data_dir": "data/history",    # Sous-dossier pour ia_events.csv + trades.csv

    # Rétention (en cycles / weekends)
    # 0 = illimitée (recommandé pour l'apprentissage long terme)
    "max_ia_events": 0,
    "max_trades":    0,
}
