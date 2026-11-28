# PRD — Feed Chef (Timeline Algorítmica baseada em Receitas)

**Versão do documento:** 1.0 · 2026-11-22
**Fonte:** fork `mauriciobc/mashdon` (base: moshidon → Mastodon for Android)
**Objetivo:** especificação completa e autocontida do recurso "Feed Chef" para reimplementação/porte em outro aplicativo, sem acesso a este repositório.
**Escopo:** toda a feature Feed Chef — modelo de receitas, persistência, motor de processamento de feed (3 estágios), NLP embarcado, logging de decisões, UI de criação/gerenciamento/visualização e compartilhamento de receitas via deep link. `AlgorithmicTimelineFragment` (reranking simples da home) é documentado à parte, pois não usa receitas.

---

## 1. Visão do produto

Feed Chef permite que o usuário crie **receitas de feed** ("recipes"): objetos JSON declarativos que descrevem, em três estágios culinários, como montar uma timeline personalizada a partir das timelines do servidor Mastodon:

| Estágio | Análogo culinário | Função |
|---|---|---|
| **PANTRY** (despensa) | Ingredientes | *De onde vêm os posts*: escopo (home/local/federado/lista), hashtags, janela de tempo, alcance de rede |
| **DIET** (dieta) | Restrições | *O que é descartado*: filtros duros, blocklist de palavras, filtro de grau de conexão |
| **KITCHEN** (cozinha) | Tempero | *Como é ordenado/condensado*: pontuação de engajamento, modificadores (frescor, sentimento, trending, calor, clusters, diversidade), ordenação por relevância TF-IDF |

Cada receita rende uma timeline adicional no app, criada/editada pelo usuário, compartilhável por link, e executada 100% **no cliente** (nenhuma API além das timelines/busca/trends padrão do Mastodon).

Requisito de produto central: **nenhuma infra de servidor**; tudo roda on-device, offline-tolerante (fallbacks explícitos) e auditável (log estruturado de cada decisão de filtro/ordenação).

---

## 2. Arquitetura de alto nível

```mermaid
flowchart LR
    subgraph UI
        L[FeedChefListFragment] --> B[FeedChefBuilderFragment]
        L --> T[FeedChefTimelineFragment]
        B --> P[FeedChefPreviewSheet]
        T --> M[MoreLikeThisTimelineFragment]
        I[FeedChefImportActivity<br/>moshidon://feedchef]
    end
    subgraph Dominio
        S[FeedRecipeStorage<br/>SharedPreferences por conta]
        E[FeedEngineImpl<br/>PANTRY→DIET→KITCHEN]
        F[FeedEngineFactory<br/>singleton por conta]
    end
    subgraph NLP
        SA[SimpleSentimentAnalyzer]
        SY[SynonymDatabase]
        TF[TFIDFCalculator]
        PS[PostSimilarityCalculator]
        KM[KMeansClustering]
        CS[ClusterSelector]
        TA[TrendAnalyzer]
        NR[NetworkReachCalculator]
    end
    UI --> S
    UI --> F --> E
    E --> S
    E --> SA & TA & NR
    E --> PS --> KM --> CS
    E --> TF --> SY
    API[API Mastodon<br/>timelines / search / trends / following] --> E
    E -->|DecisionLog JSON| D[(feed_chef_logs/)]
```

Componentes e arquivos-fonte (pacote `org.joinmastodon.android`):

| Componente | Arquivo |
|---|---|
| Contrato do motor | `algorithm/FeedEngine.java` |
| Motor (2371 linhas) | `algorithm/FeedEngineImpl.java` |
| Fábrica por conta | `algorithm/FeedEngineFactory.java` |
| Modelo da receita | `model/FeedRecipe.java` |
| Persistência | `api/session/FeedRecipeStorage.java` |
| Log de decisões | `algorithm/FeedDecisionLogger.java`, `algorithm/DecisionLog.java` |
| Utils | `algorithm/FeedChefUtils.java` |
| Tendências | `algorithm/TrendAnalyzer.java` |
| Alcance de rede | `algorithm/NetworkReachCalculator.java`, `algorithm/NetworkReachCache.java` |
| Repositório de cache | `algorithm/LocalPostRepository.java` |
| Similaridade/clusters | `algorithm/PostSimilarityCalculator.java`, `KMeansClustering.java`, `ClusterSelector.java`, `PostCluster.java`, `SimilarityCache.java` |
| Relevância | `algorithm/TFIDFCalculator.java`, `RelevanceComparator.java` |
| Sentimento | `algorithm/SimpleSentimentAnalyzer.java` |
| Sinônimos | `algorithm/SynonymDatabase.java` |
| Texto | `algorithm/TextProcessor.java` |
| Busca (não usada pelo Feed Chef core) | `algorithm/QueryExpander.java`, `CoOccurrenceAnalyzer.java`, `SemanticSearchEngine.java` |
| Órfãos (sem chamadores) | `algorithm/LanguageDetector.java`, `MultilingualVectorLoader.java` |
| Resultados | `algorithm/FeedResult.java`, `CacheWindowResult.java` |
| UI | `fragments/FeedChefListFragment.java`, `FeedChefBuilderFragment.java`, `FeedChefTimelineFragment.java`, `MoreLikeThisTimelineFragment.java`, `AlgorithmicTimelineFragment.java`, `FeedChefImportActivity.java`, `ui/sheets/FeedChefPreviewSheet.java`, `ui/feedchef/*`, `ui/displayitems/FeedFocusHeaderDisplayItem.java`, `MoreLikeThisHandler.java` |

---

## 3. Modelo de dados: `FeedRecipe`

Schema JSON completo (Gson; `@SerializedName` entre parênteses). Valores default em itálico.

```jsonc
{
  "id": "UUID-v4 obrigatório",
  "meta": { "name": "string", "icon": "nome do enum de ícones", "author": "string", "version": int },
  "pantry": {
    "scope": "home" | "local" | "federated" | "list",
    "list_id": "obrigatório se scope=list",
    "hashtags_include": ["tag", ...],        // máximo 3 buscadas em paralelo
    "hashtags_exclude": ["tag", ...],
    "fetch_strategy": "mix",                 // reservado; motor trata como descrito na §5
    "time_window_hours": 1..12 | null,
    "network_reach": {
      "enabled": false,
      "max_degrees": 1..5 | null,            // null = ilimitado
      "include_self": true,                  // sempre inclui posts do próprio usuário
      "include_unknown": false               // quando cache não pronto: false=excluir
    }
  },
  "diet": {
    "hard_filters": {
      "must_have_media": false,
      "must_have_alt_text": false,
      "no_sensitive_media": false,
      "min_content_length": 0,
      "positive_only": false                 // sentimento < 0 → filtrado
    },
    "keyword_blocklist": ["palavra", ...],   // match por \b palavra \b, case-insensitive
    "min_content_length": null               // legado; migrado para hard_filters
  },
  "kitchen": {
    "base_sort": "score" | "chronological",  // default "score"
    "modifiers": [ { "type": "freshness" | "heat" | "similarity_cluster" | "diversity"
                          | "sentiment_boost" | "trending", ...ver §7 } ],
    "active_focus_keywords": ["termo", ...],      // foco "More Like This" persistido
    "active_focus_weights": [0.85, ...],          // paralelo a keywords; null = peso 1.0
    "focus_decay": 1.0,                           // 0..1, aplicado por refresh (default: sem decaimento)
    "enable_fuzzy_matching": true,                // sinônimos + trigramas no TF-IDF
    "active_focus_hashtags": ["tag", ...]         // priorizados sobre keywords na busca
  },
  "expected_outcome": {                      // opcional; asserções para o log de decisões
    "expect_cache_window_complete": true,
    "min_pantry_items": 10,
    "min_diet_output": 5,
    "max_diet_filter_rate": 0.9,
    "min_final_items": 3
  }
}
```

Regras:

- **FR-3.1** `id` é obrigatório e não vazio. `meta` ausente → criada com `name="Untitled Recipe"`.
- **FR-3.2 (migração)** `diet.min_content_length` legado → `diet.hard_filters.min_content_length` se este ainda for 0; campo legado limpo após migração. `hard_filters` nunca fica null quando `diet` existe.
- **FR-3.3** Todas as listas de hashtag são normalizadas antes de uso: `trim()` → remover `#` → lowercase.
- Semântica dos hashtags do pantry: `hashtags_exclude` remove qualquer post que contenha a tag; `hashtags_include` não vazio **restringe** o escopo aos posts que contenham ao menos uma include (posts de hashtag-search e More-Like-This passam sem essa restrição, mas respeitam excludes).

---

## 4. Persistência (`FeedRecipeStorage`)

- **FR-4.1** Armazenamento: `SharedPreferences` nomeado `<accountID>_feed_recipes`, chave única `recipes` = array JSON de todas as receitas (Gson compartilhado do app).
- **FR-4.2** Escopo **por conta logada**; lock por conta (`ConcurrentHashMap<conta, lock>`), todas as operações `synchronized`.
- **FR-4.3** `saveRecipe` é upsert: mantém ordem (LinkedHashMap por id, último ganha), grava com `apply()` (escrita assíncrona em disco).
- **FR-4.4** `loadRecipes` é leitura pura: JSON corrompido → reset silencioso para lista vazia + log de erro; itens sem `id` são descartados; `migrate()` rodado em cada carga.
- **FR-4.5** `deleteRecipe(id)` remove e grava apenas se algo foi removido. `getRecipeById(id)` parseia tudo (limitação aceita; doc interna recomenda arquivo próprio para escala).
- **FR-4.6** `validateRecipe`: null → `IllegalArgumentException`; id ausente → exceção; nome vazio → "Untitled Recipe".

Requisito de porte: qualquer KV-store persistente por conta serve (ex.: SQLite Room, arquivo JSON por conta). Semântica exigida: upsert por id, tolerância a corrupção, migração na leitura.

---

## 5. Motor — visão geral (`FeedEngine` / `FeedEngineImpl`)

### 5.1 API

```java
enum RequestMode { INITIAL_FAST, REFRESH_NEWER, PAGINATION_OLDER }

interface FeedEngine {
  void processFeed(recipe, callback);                                    // INITIAL_FAST, count=80
  void processFeed(recipe, maxId, count, callback);                      // maxId!=null → PAGINATION_OLDER
  void processFeed(recipe, mode, maxId, sinceId, count, callback);       // completa
  void cancel(); void shutdown();
  NetworkReachCalculator getNetworkReachCalculator();
  void initPreload();                                                    // pré-carrega 1º grau de following
}
```

Callback (todos disparados na **main thread**):

- `onStageComplete(stage, items)` — PANTRY/DIET/KITCHEN/RENDERING, resultados intermediários incrementais.
- `onCompleteWithResult(FeedResult)` — resultado final.
- `onTimelineCacheUpdated(FeedResult)` — substitui a lista exibida pelo resultado da janela completa (fetch em background).
- `onError(Exception)`.

`FeedResult { items, nextPageMaxID, hasMore, scoreMap }` — `nextPageMaxID` vem da resposta **bruta** (o id mais antigo recebido, não do resultado ordenado); `scoreMap: Map<statusId, score>` permite comparação cross-página.

### 5.2 Fluxo mestre

1. **Cancelamento de tarefa anterior**: novo `processFeed` cancela a task corrente e a task de janela completa em background; `cancel()` cancela as três (principal, background, trends).
2. Em paralelo, se a receita tem modificador `trending`: inicia fetch de trends do servidor (§8.5), com cache de **5 min**.
3. `logger.startPantry()` → busca PANTRY (§6) → `onStageComplete(PANTRY, …)`.
4. `logger.startDiet()` → DIET (§7.1) + filtro de network reach (§7.2) → `onStageComplete(DIET, …)`.
5. Aguarda trend context até **2 s**; `logger.startKitchen()` → KITCHEN (§8) → trunca para `count` (**máx. 20 no fast path de janela de tempo**) → `onStageComplete(KITCHEN, …)`.
6. Dedup final por id (preserva primeira ocorrência).
7. `logger.persist()`; entrega `onCompleteWithResult`.
8. **Fast path de janela de tempo** (`INITIAL_FAST`, sem maxId, `time_window_hours != null`, escopo `federated|local`): agenda fetch da janela **completa** em background (§5.4), que emite `onTimelineCacheUpdated` por página e ao final.

### 5.3 Threading

- **FR-5.1** Três executores daemon single-thread por conta: `FeedEngine-<hash>` (pipeline), `FeedEngine-trends-<hash>` (trends + janela federada/local), `FeedEngine-moreLikeThis-<hash>` (busca More Like This on-demand).
- **FR-5.2** Chamadas HTTP são assíncronas com latch; timeout global do pantry = `30 s + 10 s × nº de hashtags (máx. 3)`; timeout por página da janela = 30 s; timeout trends = 5 s; timeout More-Like-This search = 15 s.
- **FR-5.3** Timeout não é erro fatal: entregam-se os resultados parciais coletados até então; requisições pendentes são canceladas. Cancelamento explícito → `InterruptedException`.
- **FR-5.4** Retry para **HTTP 429/503**: 2 tentativas extras, delay exponencial `400 ms · 2^(n-1) + jitter(0–300 ms)`.
- **FR-5.5** Engine é singleton por conta via `FeedEngineFactory.getOrCreate(accountID)`; `destroy(accountID)` no logout faz `shutdown()`.

### 5.4 Caminhos de fetch do PANTRY

Modos:

| Condição | Caminho |
|---|---|
| `scope=home` + `time_window_hours` + sem `maxId` | Cache local da home via `LocalPostRepository.getRecentPostsWithMetadata` (lê banco da home, pagina até 10 páginas de 100 posts ou atingir o corte da janela) |
| `scope=federated|local` + `time_window_hours` + sem `maxId` | Paginação reversa da timeline pública (§5.4.1); fast path = 1 página, background = janela completa |
| `REFRESH_NEWER` + `sinceId` | Uma chamada de timeline com `since_id`, respeitando a janela de tempo |
| demais | Chamada única do escopo + paralelo com hashtags |

#### 5.4.1 Janela de tempo federada/local (paginação por corte)

- Página de **40** itens (`GET /api/v1/timelines/public?local=true|false&limit=40&max_id=…&since_id=<snowflake>`).
- `since_id` sintético: `timestampMs << 16` (estilo Snowflake, best-effort; o filtro autoritativo é client-side sobre `created_at` do **conteúdo** — boost usa `createdAt` do wrapper).
- Stop conditions (nessa ordem): página vazia → `empty_page`; `created_at` do último item ≤ cutoff → `hit_cutoff`; estourar cap de páginas → `max_pages`; timeout/erro → `timeout`/`error`. Cap de páginas = `max(5, min(100, timeWindowHours × 10))`.
- `CacheWindowResult { items, completedByCutoff, stoppedReason, pagesFetched, oldestPostId, oldestPostTimestamp, fromCache }` — `completedByCutoff` só é true em `hit_cutoff` (cobertura incompleta é explícita, nunca inferida).
- No background fetch: após cada página, roda DIET+KITCHEN sobre o acumulado e emite `onTimelineCacheUpdated` → UI incremental.

#### 5.4.2 Fetch paralelo (modo normal)

- 1 task de escopo (home/local/federado/lista; lista exige `list_id`) + até **3 hashtags** em paralelo (`GET /api/v1/timelines/tag/:tag?limit=count`) + busca "More Like This" (§8.6) se houver foco ativo.
- hashtags só participam quando `maxId == null` (sem paginação via hashtags).
- Merge final: dedup por id na ordem moreLikeThis → hashtags → escopo; excludes aplicados a tudo; includes restringem apenas o escopo.
- `hasMore=true` somente se houve 1 única task (sem hashtags) e `itens_escopo >= count`.
- Log de pânico: se o filtro de include descartar todos os posts do escopo, warning explícito.

---

## 6. DIET (filtros)

### 6.1 Filtros duros

Avaliados sobre o **conteúdo efetivo** (`reblog != null ? reblog : status`). Ordem de avaliação (primeiro que falha, filtra):

1. `keyword_blocklist`: cada palavra (lowercase, trimmed) vira regex `\b<palavra>\b` contra `content` (HTML, lowercased) e `spoiler_text`.
2. `must_have_media`: exige ≥1 attachment.
3. `must_have_alt_text`: todo attachment deve ter `description` não vazia.
4. `no_sensitive_media`: `sensitive == true` → filtrado.
5. `min_content_length`: `getStrippedText().length() >= N` (N>0).
6. `positive_only`: sentimento do post (§9.1) deve ser `>= 0.0`.

- **FR-6.1** Toda decisão de filtro é logada (post, verdict, motivo, detalhes) — §10.
- **FR-6.2** Warnings de "dieta restritiva": 0% de aprovação, ou < 10% de aprovação → warning com taxa e filtros ativos.

### 6.2 Network Reach (filtro de grau de conexão)

Só ativo se `network_reach.enabled && max_degrees != null`.

- **Grau 0** = o próprio usuário; **grau 1** = quem o usuário segue; graus > 1 = caminhos no grafo de followings (BFS limitado no cache persistido).
- `include_self=true` sempre inclui posts do próprio autor da sessão.
- `calculateDegrees(authorId, maxDegrees)`: retorna grau, ou **-1** se desconhecido (fora do cache/fora do limite de busca).
- **Fallbacks** (quando `include_unknown=false`):
  - cache ainda carregando → modo fallback: incluir desconhecidos durante a carga;
  - cache pronto porém vazio (erro/sem followings) → fallback temporário + `logFallback("network_reach_empty_cache")`.
- `include_unknown=true` inclui posts de grau desconhecido sempre.
- Fonte de dados: `GET /api/v1/accounts/:id/following?limit=80` paginado (cap 40 páginas = 3200 followings), fetch em background no `initPreload()`, cache persistido via `CacheController` do app (grafo `updateFollowGraph/getFollowingSync/getDegreeSync`), retry com backoff (3 tentativas, 1 s × 2^n, cap 10 s, 15 s por página). **Requisito de porte:** um grafo de followings consultável por grau com persistência local — pode ser reimplementado com SQLite.

---

## 7. KITCHEN (pontuação, condensação, ordenação)

### 7.1 Score base

```
score = favouritesCount*1.0 + reblogsCount*2.5 + repliesCount*1.5
```

(contadores do conteúdo efetivo). Valores inválidos (NaN/Inf/negativos onde proibido) → fallback ao score base.

### 7.2 Modificadores multiplicativos (aplicados na ordem do array)

| Modificador | Fórmula | Parâmetros | Constantes |
|---|---|---|---|
| `freshness` | `score *= (1 - W) + W * fator` com `fator = clamp(1 - idadeMin/decayMinutes, 0, 1)`; idade negativa (futuro) → fator 1,0 | `decay_minutes` (UI default 360) | `W = 0.4` (`FRESHNESS_BLEND_WEIGHT`); com modificador `trending` presente, piso do fator em **0.2** (evita zerar posts virais antigos) |
| `sentiment_boost` | se sentimento > 0 e boost > 0: `score *= 1 + sentimento*boost` | `sentiment_boost` (0–1 na UI) | — |
| `trending` | score de tendência do post = **máximo** entre os trendScores das tags do post (+**5.0** aditivo se o próprio post está nos trending statuses do servidor); se `score_trend >= growthThreshold` (default **0.3**): `score *= 1 + score_trend` | `growth_threshold` (0–1) | trends híbridas §9.4 |
| `heat` | filtro por percentil do score: calcula `P`-ésimo percentil dos scores e remove itens com `score <= threshold`; se removeria 100%, relaxa para `score < threshold` | `percentile_threshold` (0–100; 0 = passa tudo) | log completo §10 |

### 7.3 Modificadores estruturais (aplicados após scoring, na ordem)

- **`similarity_cluster`** (condensa posts parecidos):
  - Só roda com ≥ 10 posts.
  - Similaridade par-a-par (§9.3) → clustering **K-Medoids** (§9.3.1) com `k = clamp(n/10, 1, 5)`.
  - Seleção diversa (§9.3.2): `max_per_cluster` (default 1) e `cluster_strategy` ∈ `best_score` (default) | `most_recent` | `centroid`; intercalação round-robin entre clusters.
  - Comparator de engajamento quando aplicável: `fav*1.0 + reblog*2.5 + reply*1.5`.
- **`diversity`** (limita repetição): varre a lista ordenada e mantém no máximo `max_per_cluster` (default 1) por dimensão em `diversity_dimensions` (`author` = account.id; `instance` = host da URL da conta). Estatísticas logadas.

### 7.4 Ordenação final

1. Se `active_focus_keywords` não vazio → **relevance sort** (§8.6.1), desempate cronológico descendente.
2. Senão `base_sort=chronological` → ordena por `createdAt` do conteúdo (desc).
3. Senão `score` → ordena por score desc (recalculando scores ausentes do map), desempate cronológico.

### 7.5 "More Like This" (foco de relevância)

- **Ativação:** botão por post na timeline (`MoreLikeThisHandler`). Extrai do post-alvo até **3 hashtags** (`status.tags`, lowercase) e **5 keywords** TF-IDF (corpus = feed atual; se feed vazio, o próprio post serve de corpus de 1 documento). Abre `MoreLikeThisTimelineFragment` com resultados da busca (§8.6) e, para a timeline Feed Chef, persiste o foco **na receita** (`kitchen.active_focus_keywords/hashtags/weights`) — sobrevive a restarts.
- **Pesos:** `active_focus_weights` normalizados ao máximo (0,1]; peso ≤ 0 → 0,1.
- **Decaimento:** `focus_decay` (default 1.0 = sem decaimento automático) aplicado por refresh.
- **Limpeza:** chip de "limpar foco" zera keywords/hashtags na receita e persiste + refresh.
- **Busca (fetchMoreLikeThisSearch):** até 3 buscas de hashtag (`GET /api/v2/search?q=#tag&type=statuses&limit=20`, stagger **450 ms** entre buscas para evitar 429) + 1 busca por keyword (somente se não há hashtags). Cache em memória por chave hashtags+keywords com **TTL 30 s** (limpeza de entradas > 60 s). Falha/429 → degrada silenciosamente (feed segue sem os resultados) + `logFallback`.

#### 7.5.1 Relevance sort (TF-IDF)

1. `TFIDFCalculator.buildIDFIndex(posts)` (corpus corrente).
2. Vetor de referência a partir das keywords com pesos (`FeedChefUtils.createReferenceVectorFromKeywords`).
3. Vetor TF-IDF de cada post; similaridade cosseno pré-computada uma vez (nunca dentro do `compare()`); ordena desc.
4. Fuzzy matching (default on) expande termos com sinônimos (peso ×0.5) e trigramas (×0.2) — §9.2.

---

## 8. NLP embarcado (portável, sem servidor)

### 8.1 TextProcessor (normalização de texto)

- Tokenização: `\p{L}{3,}` (letras Unicode, mín. 3 chars) sobre texto sem HTML, lowercase com **remoção de acentos** (NFD + strip `\p{Mn}`).
- Texto do post = `content` (HTML → texto) + `spoilerText` + `attachment.description` de cada mídia (alt text entra no corpus!).
- 42 stopwords fixas (em: the, and, is, of, to, in, for, on, it, this, that, with, are, was, but, not, have, has, had, from, they, them, his, her, she, him, you, your, http, https, www, com, net, org, mastodon, social, just, like, what).
- Trigramas para palavras > 3 chars; extração de emoji por ranges Unicode (`1F300–1F9FF`, `2600–26FF`, `2700–27BF` + `FE0F` opcional).
- Porte: substituir `android.text.Html.fromHtml` por qualquer strip-HTML (fallback regex `<[^>]*>`).

### 8.2 SimpleSentimentAnalyzer (VADER-lite multilíngue)

- Singleton; dicionários carregados de JSON embutido (`res/raw/sentiment_words`) em background (thread própria, `MIN_PRIORITY`).
- **Schema v2 por idioma** (`pt`, `en`, `de`, `es`, `fr`, …): `lexicon {palavra: peso −4..+4}`, `emojis {emoji: peso}`, `boosters {palavra: aditivo}`, `negators` (array → fator 0.74, ou `{palavra: fator}`), `contrast` (array). Chaves `_` são metadados. Compat v1: `positive`→+1, `negative`→−1, `intensifiers` multiplicadores → boost aditivo ±0.293.
- **Algoritmo** (saída em [−1, +1]; 0.0 se não carregado/texto vazio/idioma sem dicionário; fallback para `en`):
  1. Sinais pré: all-caps (algum token todo maiúsculo), nº de `!` (cap 4), emojis.
  2. Normaliza (lowercase + strip acentos), split `\s+`.
  3. Por token: score do léxico; booster do token **anterior** (aditivo, mantém sinal); negação com lookback de **2 tokens** → `score *= -fator`; token de contraste → `soma *= 0.5` e multiplicador 1.5 daí em diante.
  4. All-caps: `soma += 0.733 * sign`; exclamação: `amp = n*0.292` no sinal.
  5. Normalização VADER: `compound = soma / sqrt(soma² + 15)`; clamp [−1, 1].
- Uso no Feed Chef: filtro `positive_only` (DIET) e modificador `sentiment_boost` (KITCHEN).

### 8.3 SynonymDatabase

- Singleton; JSON embutido (`res/raw/synonyms.json`); formatos: multilíngue `{"pt": {termo: [sin...]}, "en": {...}}` ou legado monolíngue.
- Mapeamento **bidirecional** (termo↔sinônimo pré-processado offline — ver `tools/pre_process_synonyms.py` no repositório de origem; dados derivados de OpenThesaurus + manual, licença LGPL).
- Consulta com auto-detecção de idioma do termo (diacríticos pt `áàâãéêíóôõúç`, de `äöüß`); miss → dicionário `en`; `enable_fuzzy_matching=false` desliga o uso.
- Requisito de porte: o JSON pode ser portado literalmente; parser é trivial (array de arrays).

### 8.4 TFIDFCalculator

- Instanciado por operação (não singleton); `buildIDFIndex(corpus)` sincronizado.
- TF aumentado: `tf = 0.5 + 0.5*(count/maxFreq)`; IDF suavizado: `idf = ln(N/(1+df)) + 1`.
- Expansão (fuzzy): top **3** sinônimos por termo (peso ×**0.5**) + trigramas (×**0.2**), merge com `max`; só termos com score > 0 e len ≥ 4.
- Vetor esparso truncado em **100 termos** (min-heap) com norma euclidiana.
- Cosseno: produto interno varrendo o mapa menor; 0 se norma 0.

### 8.5 TrendAnalyzer

- `analyzeHybridTrends(posts, serverContext) → Map<tag, heat>`:
  - Decaimento exponencial por **meia-vida de 12 h** (`λ = ln2/12 ≈ 0.0578/h`); decaimento < 0.01 → skip (~80 h).
  - 1º post de um autor sobre a tag soma `1.0×decay`; repetições do mesmo autor `0.1×decay` (anti-eco).
  - Filtro de ruído: tag precisa de **≥ 2 autores únicos OU heat ≥ 1.5**.
  - Boost ×**1.5** se a tag está nas trending do servidor.
- `ServerTrendContext`: `{trendingHashtags, trendingStatusIds}` obtidos de `GET /api/v1/trends/tags?limit=20` e `GET /api/v1/trends/statuses?limit=20` (5 s de timeout combinado, cache 5 min no engine, fetch só quando a receita tem modificador `trending`).

### 8.6 Clustering

- **PostSimilarityCalculator** — `prepare(corpus)` constrói IDF + vetores cacheados; similaridade = `0.1·Jaccard(hashtags) + 0.7·cosseno(TF-IDF) + 0.2·(mesmo autor ? 1 : 0)`; mesmo id → 1.0.
- **KMeansClustering** — apesar do nome, é **K-Medoids (PAM)**: matriz de similaridade `n×n` preenchida em paralelo; medoids aleatórios distintos; ≤ **20** iterações; atribuição por argmax de similaridade; update escolhe o membro com maior soma de similaridades aos pares; coesão = similaridade média ao medoid.
- **ClusterSelector** — intercala round-robin entre clusters (até `maxPerCluster` por cluster), ordenação interna por `BEST_SCORE` (engajamento), `MOST_RECENT` (cronológico) ou `CENTROID_THEN_SCORE` (medoid primeiro).

### 8.7 Componentes sem chamadores (não portar na 1ª onda)

`LanguageDetector` e `MultilingualVectorLoader` (vetores FastText/MUSE 300-dim de assets) existem no código mas não têm chamadores; `QueryExpander`/`CoOccurrenceAnalyzer`/`SemanticSearchEngine` servem à busca semântica da aba Discover (`SearchFragment`), não ao Feed Chef. Documentados aqui apenas para completude.

---

## 9. Log de decisões (`FeedDecisionLogger` / `DecisionLog`)

Objetivo: auditoria completa de cada execução — insumo para depurar receitas e para as ferramentas Python do repo (`analyze_feed_logs.py`, `evaluate_recipes.py`, …).

- **FR-9.1** Um arquivo JSON por execução: `<filesDir>/feed_chef_logs/session_<epochMs>_<recipeId-sanitizado>.json` (pretty-printed em debug). recipeId sanitizado (regex `[a-zA-Z0-9._-]`, path-traversal bloqueado por canonical path; fallback SHA-256/UUID).
- **FR-9.2** Rotação: mantém no máximo **50** arquivos (deleta os mais antigos).
- **FR-9.3** Escrita assíncrona em background; `persist()` no fim do pipeline e no `close()`.
- **FR-9.4** Estrutura (JSON):
  - `session_id, recipe_id, timestamp`
  - `stages.pantry`: `fetched_count, deduplicated_count, hashtag_filtered_count, duration_ms, time_window_hours, cache_window_complete, cache_window_stopped_reason, cache_window_pages_fetched, cache_window_oldest_post_timestamp, pantry_latch_completed, pantry_timed_out, pantry_cancelled, pantry_has_more`
  - `stages.diet`: `input_count, output_count, duration_ms`, `network_reach_stats {cache_status, cache_size, fallback_active}`, `decisions[{post_id, author(user@host), verdict(PASSED|FILTERED), reason, details, checks{}}]`
  - `stages.kitchen`: `input_count, output_count, duration_ms`, `heat_filter {percentile, threshold_score, before_count, after_count, filtered_count, filter_rate_percent}`, `diversity_stats {author_counts, instance_counts}`, `decisions[{post_id, score_breakdown{base, freshness_factor, sentiment_boost, trend_boost, final_score}, rank, cluster_id}]` (ordenados por rank; fora da lista → rank −1)
  - `reliability {errors[], fallbacks[]}`
  - `expected_outcome` + `actual_vs_expected`: asserções da receita avaliadas no fim (janela completa ok, mínimos de pantry/diet/final, taxa máxima de filtro da diet).
- **FR-9.5** Decisões PASSED da diet são acumuladas num map auxiliar (sem duplicar por post) e mescladas no persist.

---

## 10. UI

### 10.1 FeedChefListFragment (gerenciador de receitas)

- Entrada: `EditTimelinesFragment` → "Feed Chef" (args `account`).
- Lista de receitas; FAB criar; ações por item: **abrir** (timeline), **editar**, **adicionar às timelines** (cria `TimelineDefinition` tipo `FEED_CHEF` com ícone da receita; dedupe), **excluir** (confirmação; remove também as `TimelineDefinition` correspondentes).

### 10.2 FeedChefBuilderFragment (editor, 3 abas)

- Nome + ícone; abasViewPager: **Pantry** (escopo home/local/federado/lista; lista via `GET /api/v1/lists`; chips include/exclude; slider janela 1–12 h; toggle network reach + slider graus 1–5 com 5º passo = ilimitado (`null`) + include-unknown; status do cache consultado por polling de 1 s), **Diet** (chips blocklist; switches alt-text/sensitive/positive-only; slider minLength), **Kitchen** (radio cronológico/score; sliders: heat `percentile_threshold`, cluster `similarity_threshold/max_per_cluster/strategy`, diversity, sentiment `0–1`, trending `growth_threshold` default 0.3; switch freshness default `decay_minutes=360`).
- **Receita nova padrão:** id UUID, nome "New Recipe", escopo home, diet vazia, kitchen com um modificador pré-ativo `{type: "diversity", max_per_cluster: 3, diversity_dimensions: ["author"]}`.
- Salvar → upsert na storage + sincroniza nome/ícone nas `TimelineDefinition` existentes.
- **Prévia:** bottom sheet rodando a receita não salva num `FeedEngineImpl` dedicado (com `initPreload`), mostrando estágios ao vivo ("Cooking… Stage: X").
- **Compartilhar:** JSON → Base64 URL-safe sem padding → `moshidon://feedchef?recipe=<b64>` via ACTION_SEND (fallback clipboard).

### 10.3 FeedChefTimelineFragment (timeline executando a receita)

- Entra como tab (TimelineDefinition `FEED_CHEF`) ou "abrir" da lista; receita ausente → toast de erro.
- Motor via factory singleton; geração atômica descarta callbacks obsoletos.
- Mapeamento de modos: pull-to-refresh → `REFRESH_NEWER` com `sinceId` = id mais novo conhecido; paginação → `PAGINATION_OLDER` com `maxId`; carga inicial → `INITIAL_FAST`.
- `onCompleteWithResult`: aplica filtros de usuário do app (`FilterContext.HOME`), atualiza paginação e scoreMap; no refresh, dedup + reordenação por score (sem score → fim) + botão "novos posts".
- `onTimelineCacheUpdated`: substitui/mergia a lista com o resultado da janela completa (fluxo incremental por página).
- Destruição da view: `engine.cancel()`; executor local de TF-IDF encerrado.
- O cabeçalho de foco (`FeedFocusHeaderDisplayItem`) existe mas fica oculto nesta timeline (o foco abre a timeline dedicada More Like This).

### 10.4 MoreLikeThisTimelineFragment

- Args: conta + status origem (Parcel). ViewModel (`MoreLikeThisViewModel`) chama `engine.fetchRelatedPostsForStatus(status, feed, activity, onSuccess, onError)` → busca por hashtags/keywords do post (§8.6) num executor dedicado, com `WeakReference` da Activity (sem leak; ignora callbacks se destruída).

### 10.5 FeedChefImportActivity (deep link)

- Manifest: `moshidon://feedchef` (ACTION_VIEW, BROWSABLE), atividade transparente exportada.
- Fluxo: decodifica `?recipe=` (Base64 URL-safe) → Gson → `migrate()` → valida (meta obrigatória; id ausente → novo UUID; nome/author fallback) → diálogo de confirmação → salva na conta ativa (retry em falha de gravação).

### 10.6 AlgorithmicTimelineFragment (fora do escopo de receitas)

Tab `ALGORITHMIC`: reranking da home real usando `calculateVelocityScores` (`log10(1 + replies*1.5 + reblogs*1.2 + favs*1.0) / (idade_h + 2)^1.5`, ×2 se post em trending do servidor), janela de rerank de 50 itens, DiffUtil na UI, sinal de "novos posts" quando `maxScore > média + desvio` do viewport. Contexto de trends cacheado 5 min.

---

## 11. Requisitos não funcionais

| ID | Requisito |
|---|---|
| NFR-1 | 100% on-device; nenhuma dependência de servidor próprio |
| NFR-2 | Degradar silenciosamente: timeout/erro de uma fonte não derruba o feed; fallbacks logados |
| NFR-3 | UI nunca bloqueada: toda I/O e NLP em executores dedicados; callbacks na main thread |
| NFR-4 | Cancelável em qualquer ponto (`cancel()`, novo request, destroy da view) |
| NFR-5 | Rate-limit friendly: retries com backoff, stagger de buscas, caches de trends (5 min) e de busca (30 s), `since_id` sintético para reduzir paginação |
| NFR-6 | Auditável: log de decisão por execução com asserções (`expected_outcome`) |
| NFR-7 | Memória: vetores TF-IDF truncados (100 termos), logs rotacionados (50), grafo de follows cap 3200 |
| NFR-8 | Receitas são dados portáveis (JSON + Base64 em URL), sem referência a conta |

---

## 12. Mapa de porte (o que substituir no app-alvo)

| Dependência original | Substituto exigido |
|---|---|
| `Status`, `Attachment`, `Hashtag`, `Account` (modelos Mastodon) | Modelo de post com no mínimo: `id`, `createdAt` (wrapper + conteúdo/reblog), `reblog`, `account.id`, `account.url` (host), `content` (HTML), `spoilerText`, `strippedText`, `sensitive`, `mediaAttachments[].description`, `tags[].name`, `favouritesCount`, `reblogsCount`, `repliesCount`, `language` |
| appkit `MastodonAPIRequest`/`Callback` (`GetHomeTimeline`, `GetPublicTimeline`, `GetListTimeline`, `GetHashtagTimeline`, `GetSearchResults`, `GetTrendingHashtags`, `GetTrendingStatuses`, `GetAccountFollowing`) | Cliente HTTP assíncrono com: paginação `max_id`/`since_id`, exposição de HTTP status (429/503/5xx), cancelamento |
| `AccountSessionManager`/`AccountSession`, `CacheController` | Sessão por conta + cache persistido da home timeline (paginado) + grafo de followings com consulta por grau |
| `SharedPreferences` + Gson | Qualquer KV/SQLite + serializador JSON |
| `android.util.LruCache` (SimilarityCache) | LRU qualquer (chave simétrica `min|max`) |
| Nav/Fragmentos/appkit UI (M3 sheets, NachoTextView chips, ViewPager) | Equivalentes do toolkit alvo |
| `res/raw/sentiment_words`, `res/raw/synonyms.json` | Portar os arquivos literalmente (JSON) |
| Scheme `moshidon://feedchef` | Rebrandar scheme/host do deep link |
| `BuildConfig.DEBUG` (logs FEED_AUDIT/FEED_TRACE) | Flag de debug do app-alvo |

Ordem de porte recomendada (dependências primeiro): TextProcessor → SimpleSentimentAnalyzer + SynonymDatabase → TFIDFCalculator → FeedChefUtils/RelevanceComparator → PostSimilarityCalculator → KMeansClustering → ClusterSelector → TrendAnalyzer → NetworkReachCalculator(+cache) → FeedRecipe/Storage → FeedEngineImpl → FeedDecisionLogger → UI.

---

## 13. Casos de teste de aceite (extraídos dos testes existentes)

- `FeedEngineTest/Sorting/Filter/Concurrency/Factory`, `FeedDecisionLoggerTest`, `LocalPostRepositoryTest` (unit, JVM).
- `FeedChefMathTest`, `FeedChefUtilsTest`, `KMeansClusteringTest`, `TFIDFCalculatorTest`, `PostSimilarityCalculatorTest`, `RelevanceComparatorTest`, `SimpleSentimentAnalyzerTest`, `SynonymDatabaseTest`, `TrendAnalyzerTest`, `CoOccurrenceAnalyzerTest`, `CacheWindowResultTest`.
- Instrumentados: `FeedChefBuilderFragmentTest`, `FeedChefIsolationTest` (receitas não vazam entre contas), `FeedChefViewModelTest`, `GlobalUserPreferencesTest`.
- Cenários manuais documentados: `docs/HOW_TO_TEST_FEDERATED_8H_RECIPE.md` (receita federada com janela de 8 h: fast path devolve 20 itens imediatos; background completa a janela e emite `onTimelineCacheUpdated` por página; `cache_window_complete=true` no log).

---

## Apêndice A — Constantes exatas (referência rápida)

| Constante | Valor | Onde |
|---|---|---|
| Score base | fav 1.0 / reblog 2.5 / reply 1.5 | KITCHEN |
| FRESHNESS_BLEND_WEIGHT | 0.4 | freshness |
| FRESHNESS_FLOOR_FOR_TRENDING | 0.2 | freshness+trending |
| Freshness decay (UI default) | 360 min | builder |
| Trend half-life | 12 h (λ=ln2/12≈0.0578/h) | TrendAnalyzer |
| SERVER_TAG_BOOST / status boost | 1.5 / 2.0 (hotness) e +5.0 (trend score) | TrendAnalyzer / KITCHEN |
| Trending threshold default | 0.3 | KITCHEN |
| Heat fallback | `<=` → `<` se filtraria 100% | heat |
| Similarity weights | tag 0.1 / texto 0.7 / autor 0.2 | PostSimilarityCalculator |
| K clusters | clamp(n/10, 1, 5); KMedoids ≤ 20 iterações | clustering |
| Cluster mínimo de posts | 10 | similarity_cluster |
| Diversity default | maxPerCluster 3 (receita nova), dimensão author | builder |
| TF-IDF | tf=0.5+0.5·(f/max); idf=ln(N/(1+df))+1; cap 100 termos; sinônimo ×0.5; trigrama ×0.2; expansão len≥4 | TFIDFCalculator |
| Sentimento | α=15 (VADER); `!`×0.292 cap 4; all-caps +0.733; negação fator 0.74 lookback 2; contraste ×0.5 e 1.5 | SimpleSentimentAnalyzer |
| Timeouts | pantry 30s+10s/hashtag; página 30s; trends 5s (espera) / 2s (espera no pipeline); MLT 15s; cache home 60s | engine |
| Retry | 2 tentativas; 400 ms·2^(n−1)+jitter≤300 ms; 429/503 | engine |
| Página pública (janela) | 40 itens; cap páginas = max(5, min(100, horas×10)) | time window |
| Cache home local | páginas de 100, máx. 10; getAll = 168 h | LocalPostRepository |
| Trends cache | 5 min | engine |
| MLT search | limit 20/busca, ≤3 hashtags + 1 keyword, stagger 450 ms, cache TTL 30 s | engine |
| Followings | 80/página, máx. 40 páginas; retry 3× (1 s·2^n cap 10 s) | NetworkReach |
| Logs | 50 arquivos, `<filesDir>/feed_chef_logs/` | FeedDecisionLogger |
| Janela UI | 1–12 h | builder |
