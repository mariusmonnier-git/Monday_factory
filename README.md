# Monday Factory v2

Bot de trading weekend dual-mode sur Hyperliquid (perps TradFi).

## Modes

- **Mean Reversion** (weekends calmes) : trade les gaps JPY/USDC et EUR/USDC
- **Sentinel** (weekends agites) : trade sur evenements geopolitiques/macro (GOLD, JPY, CL-USDC)

## IA

6 votants : Claude + GPT + FinBERT + Phi-3-mini + TF-IDF local + Keywords

## Lancement

```bash
# 1. Copier .env.example vers .env et remplir les cles
cp .env.example .env

# 2. Lancer avec Docker
docker compose up -d

# 3. Voir les logs
docker compose logs -f

# 4. Dashboard web
# http://localhost:5555
```

## Lancement sans Docker

```bash
pip install -r requirements.txt
python -m src.main --mode paper
```
