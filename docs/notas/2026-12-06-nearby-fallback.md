# 2026-12-06 — /api/nearby com reserva Nominatim

**Problema:** o Overpass público (`overpass-api.de`) ficou saturado (502/timeout) e `/api/nearby` devolvia 503.

**Decisão:** `nearby_places` tenta o Overpass (6 s, dentro do circuit breaker). Se falhar, `nearby_nominatim` busca `[pharmacy]`, `[restaurant]`, `[museum]` e `[attraction]` no Nominatim (`bounded=1`, viewbox do raio) e converte para o formato de elementos do Overpass. Se os dois falharem: cache stale (até 24 h) ou 503 com `Retry-After: 30`.

**Limites:** 40 itens por categoria; turismo só museu e atração; 1 req/s do Nominatim (a 1ª chamada leva ~10 s, depois cache de 15 min). Para cobertura total, usar Overpass próprio.

**Verificado:** pytest 149 passed; ao vivo, raio 1 km = 35 locais, 2 km = 50.
