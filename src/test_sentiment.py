"""
🧪 TEST SENTIMENT — Monday Factory v2
Vérifie l'IA de sentiment avec des batches de fausses news.

Usage :
    python test_sentiment.py             # Tous les scénarios
    python test_sentiment.py geo         # Scénario géopolitique uniquement
    python test_sentiment.py --verbose   # Affiche les votes individuels

Ce script injecte directement des news factices dans le pipeline complet
(fetch → pondération source → vote multi-modèle → décision finale)
sans passer par les APIs de news externes.
"""

import sys
import os
import json
import logging
import textwrap
from typing import Dict, List, Tuple

# ─── Forcer UTF-8 ─────────────────────────────────────────────────────────────
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# ─── Setup logging léger ──────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.WARNING,              # Silencer les logs internes pendant les tests
    format="%(levelname)s %(name)s: %(message)s",
)
# Activer uniquement le local model pour voir ses prédictions
logging.getLogger("monday_factory.local_model").setLevel(logging.INFO)

# ─── Imports projet ───────────────────────────────────────────────────────────
sys.path.insert(0, os.path.dirname(__file__))
import config
from sentiment_v2 import SentimentAnalyzerV2


# =============================================================================
# SCÉNARIOS DE TEST
# Chaque scénario : (news_list, expected_mode, expected_direction, description)
# =============================================================================

SCENARIOS: Dict[str, Tuple[List[dict], str, str, str]] = {

    # ── 1. CRISE GÉOPOLITIQUE MAJEURE ─────────────────────────────────────────
    "geo_crisis": (
        [
            {
                "title":       "Russia launches full-scale military invasion of Ukraine neighbor",
                "description": "Russian forces crossed the border at 3am, NATO holds emergency summit",
                "source":      "reuters.com",
                "url":         "https://reuters.com/geo/russia",
                "reliability": 1.0,
            },
            {
                "title":       "NATO activates Article 5, troops mobilized on eastern flank",
                "description": "Emergency NATO meeting confirms military threat, markets in freefall",
                "source":      "bloomberg.com",
                "url":         "https://bloomberg.com/nato",
                "reliability": 1.0,
            },
            {
                "title":       "Gold surges 3%, yen jumps as risk-off sentiment sweeps markets",
                "description": "Safe-haven assets rally as geopolitical tensions escalate sharply",
                "source":      "ft.com",
                "url":         "https://ft.com/markets",
                "reliability": 0.75,
            },
        ],
        "SENTINEL", "risk_off",
        "Invasion militaire majeure → SENTINEL risk_off attendu",
    ),

    # ── 2. FED HAWKISH SURPRISE ───────────────────────────────────────────────
    "fed_hawkish": (
        [
            {
                "title":       "Federal Reserve surprises with emergency 75bps rate hike",
                "description": "CPI at 9.1% forces FOMC emergency decision, dollar surges",
                "source":      "federal reserve",
                "url":         "https://federalreserve.gov",
                "reliability": 1.0,
            },
            {
                "title":       "Fed Chair Powell: more hikes coming, no pivot in sight",
                "description": "Hawkish FOMC statement crushes rate cut expectations",
                "source":      "bloomberg.com",
                "url":         "https://bloomberg.com/fed",
                "reliability": 1.0,
            },
            {
                "title":       "Treasury yields spike to 5%, equities sell off sharply",
                "description": "Rate hike shock triggers bond market selloff and equity correction",
                "source":      "wsj.com",
                "url":         "https://wsj.com/rates",
                "reliability": 0.75,
            },
        ],
        "SENTINEL", "risk_off",
        "Hausse Fed surprise → SENTINEL risk_off attendu",
    ),

    # ── 3. FED DOVISH / PIVOT ─────────────────────────────────────────────────
    "fed_dovish": (
        [
            {
                "title":       "Federal Reserve cuts rates by 50 basis points, pivots to easing",
                "description": "FOMC votes unanimously for rate cut as inflation falls to 2% target",
                "source":      "federal reserve",
                "url":         "https://federalreserve.gov",
                "reliability": 1.0,
            },
            {
                "title":       "Fed signals further rate cuts ahead, economy seen slowing",
                "description": "Dovish Fed statement boosts equities and risk assets globally",
                "source":      "bloomberg.com",
                "url":         "https://bloomberg.com/fed-dovish",
                "reliability": 1.0,
            },
            {
                "title":       "Risk-on: equities rally, dollar falls, EM currencies surge",
                "description": "Rate cut cycle begins, markets price in 4 more cuts this year",
                "source":      "ft.com",
                "url":         "https://ft.com/fed",
                "reliability": 0.75,
            },
        ],
        "SENTINEL", "risk_on",
        "Pivot Fed dovish → SENTINEL risk_on attendu",
    ),

    # ── 4. OPEC COUPE LA PRODUCTION ───────────────────────────────────────────
    "opec_cut": (
        [
            {
                "title":       "OPEC+ agrees surprise 2 million barrel production cut",
                "description": "Saudi Arabia leads surprise cut, oil prices jump 6% on news",
                "source":      "reuters.com",
                "url":         "https://reuters.com/opec",
                "reliability": 1.0,
            },
            {
                "title":       "Oil surges above $95, gasoline prices to spike globally",
                "description": "OPEC supply cut catches markets off guard, energy stocks rally",
                "source":      "bloomberg.com",
                "url":         "https://bloomberg.com/oil",
                "reliability": 1.0,
            },
        ],
        "SENTINEL", "risk_off",
        "Coupe OPEC surprise → SENTINEL attendu (opec_cut)",
    ),

    # ── 5. BOJ HAUSSE DES TAUX ────────────────────────────────────────────────
    "boj_hawk": (
        [
            {
                "title":       "Bank of Japan raises rates to 0.5%, first hike in 17 years",
                "description": "BOJ abandons ultra-loose policy, yen surges 3% against dollar",
                "source":      "boj.or.jp",
                "url":         "https://boj.or.jp/press",
                "reliability": 1.0,
            },
            {
                "title":       "Yen jumps most in 2 years after BOJ surprise rate decision",
                "description": "Carry trade unwind begins, yen strengthens across all pairs",
                "source":      "bloomberg.com",
                "url":         "https://bloomberg.com/boj",
                "reliability": 1.0,
            },
        ],
        "SENTINEL", "risk_on",
        "BOJ hawkish → SENTINEL risk_on (boj_hawk, yen monte)",
    ),

    # ── 6. WEEKEND CALME — MEAN REVERSION ────────────────────────────────────
    "calm_weekend": (
        [
            {
                "title":       "Markets quiet over the long weekend, no major catalysts",
                "description": "Light economic calendar, low volumes, forex majors stable",
                "source":      "forexlive.com",
                "url":         "https://forexlive.com",
                "reliability": 0.50,
            },
            {
                "title":       "Dollar slightly higher in thin Asian trading, no fresh news",
                "description": "Currency markets range-bound, traders await next week data",
                "source":      "cnbc.com",
                "url":         "https://cnbc.com/forex",
                "reliability": 0.75,
            },
            {
                "title":       "Gold flat near support, oil steady, indices mixed",
                "description": "No geopolitical or macro catalysts over the weekend",
                "source":      "reuters.com",
                "url":         "https://reuters.com/markets",
                "reliability": 1.0,
            },
        ],
        "MR", "neutral",
        "Weekend calme → mode MR attendu (mean reversion)",
    ),
}


# =============================================================================
# Couleurs terminal (cross-platform)
# =============================================================================
class C:
    GREEN  = "\033[92m"
    RED    = "\033[91m"
    YELLOW = "\033[93m"
    CYAN   = "\033[96m"
    BOLD   = "\033[1m"
    RESET  = "\033[0m"


def colored(text: str, color: str) -> str:
    return f"{color}{text}{C.RESET}"


# =============================================================================
# RUNNER
# =============================================================================

def run_scenario(
    name: str,
    news: List[dict],
    expected_mode: str,
    expected_direction: str,
    description: str,
    analyzer: SentimentAnalyzerV2,
    verbose: bool = False,
) -> bool:
    """Exécute un scénario et retourne True si le résultat est correct."""

    print(f"\n{'─' * 65}")
    print(colored(f"  SCÉNARIO : {name.upper()}", C.BOLD + C.CYAN))
    print(f"  {description}")
    print(f"  News injectées : {len(news)}")
    print("─" * 65)

    result = analyzer.run_with_news(news)

    mode      = result.get("mode",      "?")
    direction = result.get("direction", "?")
    score     = result.get("score",     0.0)
    consensus = result.get("consensus", False)
    conviction = result.get("conviction", 0.0)
    votes     = result.get("votes",     [])

    # Afficher les votes individuels si --verbose
    if verbose and votes:
        print(f"\n  Votes individuels ({len(votes)}) :")
        for v in votes:
            model_name = v.get("model", "?")
            print(
                f"    [{model_name:12s}] score={v.get('score', 0):.2f} "
                f"dir={v.get('direction', '?'):8s} "
                f"evt={v.get('event_type', '?'):15s} "
                f"w={v.get('weight', 0):.2f}"
            )

    # Verdict
    mode_ok = (mode == expected_mode)
    dir_ok  = (
        direction == expected_direction
        or expected_direction == "neutral"   # Neutre = pas de direction attendue
    )
    passed  = mode_ok and dir_ok

    symbol  = colored("✅ PASS", C.GREEN) if passed else colored("❌ FAIL", C.RED)

    print(f"\n  Score         : {score:.3f}")
    print(f"  Direction     : {colored(direction, C.YELLOW):30s} attendu: {expected_direction}")
    print(f"  Mode          : {colored(mode, C.YELLOW):30s} attendu: {expected_mode}")
    print(f"  Consensus     : {'OUI' if consensus else 'NON'}")
    print(f"  Conviction    : {conviction:.2f}")
    print(f"\n  Résultat      : {symbol}")

    if not passed:
        reasons = []
        if not mode_ok:
            reasons.append(f"mode: {mode} ≠ {expected_mode}")
        if not dir_ok:
            reasons.append(f"direction: {direction} ≠ {expected_direction}")
        print(colored(f"  ⚠️  Écart détecté : {', '.join(reasons)}", C.RED))

    return passed


def main():
    verbose = "--verbose" in sys.argv
    filter_scenario = next(
        (a for a in sys.argv[1:] if not a.startswith("--")), None
    )

    print()
    print(colored("╔══════════════════════════════════════════════════════════════╗", C.BOLD))
    print(colored("║   🧪  MONDAY FACTORY v2 — TEST SENTIMENT (FAKE NEWS)         ║", C.BOLD))
    print(colored("╚══════════════════════════════════════════════════════════════╝", C.BOLD))
    print()

    # Initialiser l'analyseur (sans exchange pour les tests, pas de check prix)
    analyzer = SentimentAnalyzerV2(config.SENTIMENT_V2, exchange=None)

    local_model = analyzer.get_local_model()
    if local_model:
        s = local_model.get_stats()
        print(f"  🤖 Local model actif : {s['embedder']}")
        print(f"     Bootstrap: {s['bootstrap_examples']} ex | Réels: {s['real_examples']} ex")
    else:
        print("  ⚠️  Local model inactif (scikit-learn manquant?)")

    api_status = []
    if analyzer.anthropic_key: api_status.append("Claude ✅")
    else:                      api_status.append("Claude ❌")
    if analyzer.openai_key:    api_status.append("GPT ✅")
    else:                      api_status.append("GPT ❌")
    print(f"  API: {' | '.join(api_status)}")
    print()

    # Filtrer les scénarios si demandé
    scenarios_to_run = {
        k: v for k, v in SCENARIOS.items()
        if filter_scenario is None or filter_scenario in k
    }

    if not scenarios_to_run:
        print(f"Scénario '{filter_scenario}' introuvable.")
        print(f"Disponibles : {', '.join(SCENARIOS.keys())}")
        return

    # Exécuter
    results = {}
    for name, (news, expected_mode, expected_dir, desc) in scenarios_to_run.items():
        passed = run_scenario(
            name, news, expected_mode, expected_dir, desc, analyzer, verbose,
        )
        results[name] = passed

    # Résumé final
    total  = len(results)
    passed = sum(results.values())
    failed = total - passed

    print()
    print("═" * 65)
    print(colored(f"  RÉSUMÉ : {passed}/{total} scénarios réussis", C.BOLD))
    print("═" * 65)

    if failed:
        print(colored("\n  Scénarios échoués :", C.RED))
        for name, ok in results.items():
            if not ok:
                print(f"    ✗ {name}")
        print()
        print(textwrap.dedent("""
  Note : Un échec n'est pas forcément un bug.
  Si aucune clé API n'est configurée, seuls le local model et les
  keywords votent. Le score peut rester en zone grise (0.45-0.70)
  → mode SKIP au lieu de SENTINEL/MR.
  Ajoutez vos clés dans .env pour un vote plus robuste.
        """).strip())
    else:
        print(colored("\n  ✅ Tous les scénarios ont réussi !", C.GREEN))

    print()


if __name__ == "__main__":
    main()
