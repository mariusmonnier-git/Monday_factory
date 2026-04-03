"""
🧠 PHI-3-MINI MODEL — Monday Factory v2

Microsoft Phi-3-mini-4k-instruct quantisé Q4_K_M via llama-cpp-python.
Taille GGUF : ~2.3 GB   |   RAM active : ~2.5 GB   |   CPU only

Complémentarité avec FinBERT :
  • FinBERT  → sentiment financier textuel standard (Fed, résultats, inflation)
  • Phi-3    → raisonnement géopolitique, événements complexes, multi-langue

Setup (deux étapes) :
    pip install llama-cpp-python huggingface_hub

    # Option A — Téléchargement automatique au 1er run (recommandé) :
    #   Le bot télécharge le GGUF depuis HuggingFace automatiquement.

    # Option B — Manuel :
    #   Télécharger : https://huggingface.co/microsoft/Phi-3-mini-4k-instruct-gguf
    #   Fichier : Phi-3-mini-4k-instruct-q4.gguf (~2.3 GB)
    #   Placer dans le dossier défini par LOCAL_MODEL.model_dir dans config.py
"""

import json
import logging
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger("monday_factory.phi3")

# ─── Constantes ───────────────────────────────────────────────────────────────

GGUF_FILENAME = "Phi-3-mini-4k-instruct-q4.gguf"
HF_REPO_ID    = "microsoft/Phi-3-mini-4k-instruct-gguf"

_SYSTEM = (
    "You are a senior risk analyst at JPMorgan. "
    "Analyze weekend news for Monday forex/commodity market risk. "
    "Respond ONLY with valid JSON, no markdown, no explanation."
)

_USER_TEMPLATE = """Weekend news for market risk analysis:

{news_text}

JSON response (ONLY this, nothing else):
{{
  "score": 0.XX,
  "direction": "risk_off|risk_on|neutral",
  "event_type": "geo|geo_mideast|macro_hawkish|macro_dovish|opec_cut|opec_hike|boj_hawk|none",
  "reason": "one line",
  "confidence": 0.XX
}}

Score: 0.0=calm, 0.4=moderate, 0.7=significant, 0.9=crisis"""

_VALID_DIRS = {"risk_off", "risk_on", "neutral"}
_VALID_EVTS = {
    "geo", "geo_mideast", "macro_hawkish", "macro_dovish",
    "opec_cut", "opec_hike", "boj_hawk", "none",
}


class Phi3Model:
    """
    Voter Phi-3-mini-Q4 — raisonnement LLM local (sans API).
    Retourne le même format que les autres voters.
    """

    def __init__(self, config: dict):
        self.cfg = config
        self.model_dir = Path(config.get("model_dir", "."))
        self.model_path = self.model_dir / GGUF_FILENAME
        self._llm = None
        self._available = False
        self._load()

    # ─── Chargement ───────────────────────────────────────────────────────────

    def _load(self):
        """Tente de charger Phi-3 (télécharge le GGUF si absent)."""
        if not self.model_path.exists():
            self._try_auto_download()

        if not self.model_path.exists():
            logger.warning(
                f"[Phi-3] GGUF introuvable : {self.model_path}\n"
                f"  Téléchargement automatique via : pip install huggingface_hub\n"
                f"  Source : https://huggingface.co/{HF_REPO_ID}\n"
                f"  Fichier attendu : {GGUF_FILENAME} (~2.3 GB)"
            )
            return

        try:
            from llama_cpp import Llama
            logger.info(
                f"[Phi-3] Chargement {GGUF_FILENAME} "
                f"(n_ctx=2048, n_threads=4, CPU)…"
            )
            self._llm = Llama(
                model_path=str(self.model_path),
                n_ctx=2048,
                n_threads=4,
                n_gpu_layers=0,     # CPU only — compatible Windows/Linux/Mac
                verbose=False,
                seed=42,
            )
            self._available = True
            logger.info("[Phi-3] ✅ Phi-3-mini-Q4 chargé (~2.5 GB RAM)")

        except ImportError:
            logger.warning(
                "[Phi-3] llama-cpp-python non installé → Phi-3 inactif\n"
                "  Installer : pip install llama-cpp-python"
            )
        except Exception as e:
            logger.warning(f"[Phi-3] Erreur chargement: {e}")

    def _try_auto_download(self):
        """Télécharge le GGUF depuis HuggingFace si huggingface_hub est installé."""
        try:
            from huggingface_hub import hf_hub_download
            logger.info(
                f"[Phi-3] Téléchargement automatique ({GGUF_FILENAME} ~2.3 GB)…"
            )
            self.model_dir.mkdir(parents=True, exist_ok=True)
            hf_hub_download(
                repo_id=HF_REPO_ID,
                filename=GGUF_FILENAME,
                local_dir=str(self.model_dir),
                local_dir_use_symlinks=False,
            )
            logger.info(f"[Phi-3] ✅ Modèle téléchargé dans {self.model_dir}")
        except ImportError:
            logger.info(
                "[Phi-3] huggingface_hub absent — téléchargement manuel requis\n"
                "  pip install huggingface_hub"
            )
        except Exception as e:
            logger.warning(f"[Phi-3] Téléchargement échoué: {e}")

    def is_available(self) -> bool:
        return self._available and self._llm is not None

    # ─── Prédiction ───────────────────────────────────────────────────────────

    def predict(self, news: List[dict]) -> Optional[dict]:
        """
        Génère une analyse de risque via Phi-3-mini.
        Retourne : {score, direction, event_type, reason, confidence, model}
        """
        if not self.is_available():
            return None

        # Construire le texte news (top 15, ~1 500 chars max)
        lines = []
        for n in sorted(news, key=lambda x: -x.get("reliability", 0.25))[:15]:
            title = n.get("title", "").strip()
            desc  = n.get("description", "").strip()[:120]
            src   = n.get("source", "")
            rel   = n.get("reliability", 0.25)
            if title:
                lines.append(f"[{src}|{rel:.0%}] {title}. {desc}")

        if not lines:
            return None

        news_text = "\n".join(lines)
        prompt = (
            f"<|system|>\n{_SYSTEM}\n<|end|>\n"
            f"<|user|>\n{_USER_TEMPLATE.format(news_text=news_text)}\n<|end|>\n"
            f"<|assistant|>\n"
        )

        try:
            output = self._llm(
                prompt,
                max_tokens=300,
                temperature=0.10,       # Très déterministe
                repeat_penalty=1.1,
                stop=["<|end|>", "\n\n", "```"],
                echo=False,
            )
            raw = output["choices"][0]["text"].strip()

            # Extraire le JSON
            start = raw.find("{")
            end   = raw.rfind("}") + 1
            if start == -1 or end <= 0:
                logger.warning(f"[Phi-3] Pas de JSON dans la réponse: {raw[:120]}")
                return None

            data = json.loads(raw[start:end])

            score      = float(data.get("score",      0.15))
            direction  = str(data.get("direction",    "neutral"))
            event_type = str(data.get("event_type",   "none"))
            reason     = str(data.get("reason",       ""))
            confidence = float(data.get("confidence", 0.50))

            # Validation stricte
            if direction  not in _VALID_DIRS: direction  = "neutral"
            if event_type not in _VALID_EVTS: event_type = "none"
            score      = round(max(0.0, min(1.0, score)), 3)
            confidence = round(max(0.0, min(1.0, confidence)), 3)

            logger.info(
                f"[Phi-3] dir={direction} score={score:.2f} "
                f"evt={event_type} | {reason[:80]}"
            )

            return {
                "score":      score,
                "direction":  direction,
                "event_type": event_type,
                "reason":     reason,
                "confidence": confidence,
                "model":      "phi3",
            }

        except json.JSONDecodeError as e:
            logger.error(f"[Phi-3] JSON invalide: {e} — Texte: {raw[:200]}")
            return None
        except Exception as e:
            logger.error(f"[Phi-3] Erreur prédiction: {e}")
            return None
