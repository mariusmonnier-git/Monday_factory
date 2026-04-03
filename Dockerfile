FROM python:3.12-slim

WORKDIR /app

# Dependances systeme (pour llama-cpp-python si besoin)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

# Installer les dependances Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copier le code source
COPY src/ src/

# Creer les dossiers de donnees
RUN mkdir -p /app/data /app/data/history /app/data/models

# Variables d'environnement
ENV PYTHONUNBUFFERED=1
ENV TZ=Europe/Paris

# Point d'entree
CMD ["python", "-m", "src.main", "--mode", "paper"]
