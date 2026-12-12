# Rozbor stylu a nálady skladeb (MIX-NOVE v2). Samostatný obraz -- Essentia
# s TensorFlow je velká a API/worker ji nepotřebují. Modely: essentia.upf.edu,
# váhy CC BY-NC-SA 4.0 (jen nekomerčně), kód Essentia AGPL-3.0.
FROM python:3.11-slim

WORKDIR /app
RUN apt-get update && apt-get install --no-install-recommends -y curl && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir essentia-tensorflow==2.1b6.dev1389 numpy

ARG BASE=https://essentia.upf.edu/models
RUN mkdir /models && cd /models \
    && curl -sfLO $BASE/feature-extractors/discogs-effnet/discogs-effnet-bs64-1.pb \
    && for h in genre_discogs400 mood_happy mood_sad mood_relaxed mood_aggressive mood_acoustic mood_electronic voice_instrumental danceability; do \
         curl -sfLO $BASE/classification-heads/$h/$h-discogs-effnet-1.pb \
         && curl -sfLO $BASE/classification-heads/$h/$h-discogs-effnet-1.json; done

COPY analyze.py .
CMD ["nice", "-n", "10", "python", "analyze.py"]
