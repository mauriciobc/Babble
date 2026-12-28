# O que o Babble faz

O inventário completo de recursos. O [README](../README.md) traz a versão curta.

## Leitura

- As timelines Início, Local e Federada, atualizadas ao vivo por streaming; uma
  publicação que chegou por uma hashtag que você segue diz isso acima do
  cabeçalho.
- Explorar: publicações, hashtags e notícias em alta, além de pessoas que talvez
  você queira seguir.
- Fios com a publicação em foco no meio, e perfis com as publicações.
- Notificações, com um filtro de Menções para quando só interessa quem fala com
  você.
- Mensagens diretas, itens salvos, favoritos, listas, hashtags seguidas e
  timelines salvas de múltiplas hashtags.
- Citações, histórico de edições e quem impulsionou ou favoritou alguma coisa.
- Publicações que vêm do Bluesky pela ponte *Bridgy Fed* são lidas de forma
  nativa: uma publicação que cita outra mostra a publicação citada como um
  cartão, e o cartão abre uma página do Bluesky somente leitura com a
  publicação, as publicações que ela cita e as respostas a ela.
  - Emoji personalizado em linha onde aparecer um `:shortcode:`, e um visualizador
  de mídia com zoom, vídeo, áudio e texto alternativo. Um vídeo pode sair do
  visualizador para um pequeno cartão de picture-in-picture e continuar tocando
  enquanto você rola. A coluna web faz o mesmo com páginas da web:
  `Minimize to Picture-in-Picture` leva a página — com o vídeo que ela está
  tocando — para um cartão flutuante que fica visível enquanto você lê.
- Formatação Markdown em linha nas publicações (**negrito**, *itálico*,
  ~~riscado~~, `code` e blocos de código), além da formatação HTML enviada
  pelos servidores.
- Anúncios da instância, com reações.
- O seu #Wrapstodon do ano, se o seu servidor tiver um para você.

## Catch Up

- Do seu próprio lugar na barra lateral: escolha um intervalo de tempo, volte
  pela timeline inicial até ele e leia o resultado de duas maneiras — uma grade
  bento com as publicações, links e hashtags mais relevantes, ou uma lista
  compacta de todas as publicações.
- Cada execução é salva como um instantâneo imutável, que só é refeito quando
  você escolhe um novo período.

![Um fio](../../data/screenshots/thread.png)

## Feed Chef

- Uma timeline só sua, montada a partir de uma *receita*: escolha de onde vêm
  as publicações (Início, Local, Federada ou uma das suas listas, com hashtags
  para incluir ou excluir), o que elas precisam passar (uma *dieta*: palavras
  bloqueadas, mídia, texto alternativo, sensibilidade, tom, tamanho mínimo,
  só quem você segue) e como são ordenadas e equilibradas (uma *cozinha*:
  engajamento, atualidade, assuntos em alta, um limite por pessoa ou servidor,
  agrupamento de publicações semelhantes). Comece por um modelo ou por uma
  receita em branco, no construtor de receitas, que conta as publicações
  correspondentes conforme você muda e pode mostrar uma pré-visualização.
- Um *nível de calor* (Frio, Morno, Quente, Fogo) oculta a metade menos
  engajada, três em cada quatro ou nove em cada dez publicações — descendo
  um nível em páginas pequenas para sobrarem ao menos quatro publicações
  na página. As publicações entre as mais engajadas ganham o selo Popular,
  e as novas que pontuam bem esperam atrás de uma pílula em vez de mover a
  página.
- Cada publicação mostrada pode dizer por que está ali (*Por que esta
  publicação?*), e um Relatório da cozinha resume os últimos preparos,
  incluindo quantas publicações cada regra deixou de fora e qualquer coisa
  que não pôde ser carregada.
  Um indicador de saúde e sugestões ajudam a melhorá-la. Uma sugestão pode
  ser testada como um breve experimento: ela alterna com a sua receita nas
  próximas atualizações e é julgada pelos seus próprios favoritos,
  impulsos e itens salvos nas publicações novas que cada versão mostrou (uma
  publicação que as duas versões mostraram não conta). Ela só é mantida
  quando a diferença é clara; caso contrário, a sua receita continua como
  estava. A maioria dos experimentos termina sem um resultado claro, a menos
  que você reaja muito, e o Relatório da cozinha mostra as reações de cada
  versão. Suas reações ficam neste dispositivo, e *Limpar logs de auditoria*
  as remove; limpá-los durante um experimento o encerra sem um resultado
  claro, e a sua receita continua como estava.
- O Feed Chef também guarda neste dispositivo um pequeno registro da
  atividade das suas timelines: quantas publicações chegaram, quão antigas
  eram, quão quentes estavam as hashtags e quais palavras várias pessoas
  usaram, contado a cada recarga. Ele ainda não muda nada na ordenação; mede
  se um limite que se adapta à sua timeline ajudaria. Mensagens diretas e o
  texto de menções e links ficam de fora, o registro nunca é enviado nem
  exportado, e *Limpar logs de auditoria* o remove.
- *Mais parecidas com esta*, em uma publicação, foca a timeline nas hashtags e
  palavras dela.
- Recarregar uma receita mantém as publicações já buscadas, busca o que é mais
  novo e ordena o conjunto combinado de novo. As publicações que já estão na
  tela permanecem apesar do calor, do agrupamento e dos limites por pessoa ou
  servidor; a dieta, o filtro de quem você segue e os filtros da sua conta
  continuam valendo.
- Fixe uma receita na barra lateral e compartilhe-a como link ou QR code; abrir
  um link do Feed Chef pergunta antes de importar a receita para a sua conta.
- Desative na seção Barra lateral das Preferências: ele deixa de ser carregado e não faz
  nenhuma requisição.
- As publicações que uma receita já buscou ficam no seu computador por seis
  horas. Ir para outro lugar e voltar começa por essa lista, sem cozinhar a
  receita de novo; editar a receita ou deixar as seis horas passarem começa
  do zero.

## Escrita

- Envio de mídia (cole, arraste ou tire uma captura de tela direto do
  compositor), avisos de conteúdo, enquetes, citações e seleção de idioma.
- Verificação ortográfica enquanto você digita.
- Sugestões de `@mention` e `#hashtag` enquanto você digita. As hashtags que
  você usou recentemente, que mantém no seu perfil ou que segue vêm primeiro. O
  que você digita depois do `#` é enviado à sua própria instância para buscar
  hashtags correspondentes, como acontece com `@mention`.
- Rascunhos e publicações agendadas para quando você preferir falar amanhã.
  Editar uma publicação agendada preserva as escolhas da enquete, a duração
  exata, os sinalizadores da enquete, o idioma, a sensibilidade e a política de
  citação. Configurações não suportadas são recusadas antes de alterar o
  compositor ou o registro no servidor.
  O tratamento dos campos segue o
  [contrato ScheduledStatus](https://docs.joinmastodon.org/entities/ScheduledStatus/).
- Edições agendadas criam uma substituta antes de remover a original. Se a
  remoção falhar, o compositor bloqueia o envio e mostra **Tentar remover
  novamente**, que tenta de novo apenas a exclusão original. Fechar exige um
  aviso de publicação duplicada; reabrir o compositor em cache mantém esse
  estado de recuperação. Depois de sair ou de remover a conta, use a lista de
  publicações agendadas do servidor para resolver qualquer duplicata que
  tenha sobrado.
- Cancelar uma resposta restaura o texto e o modo de publicação do rascunho
  anterior. Citações não herdam o alvo de atualização de uma edição inacabada, e
  trechos de fio não repetem uma citação anterior nem anexos já usados.
- Fios: com **Manter aberto para um fio** ligado, o título conta a publicação que
  você está escrevendo ("Conversa · Publicação 2") e uma faixa esmaecida mostra o
  fim da anterior. Responder à última das suas próprias publicações retoma o
  fio com o número certo, e editar uma delas mostra a sua posição ("Editar
  publicação · 2/5"). O fio é lido da sua instância; se isso falhar, o compositor
  se comporta como sempre.
- Uma resposta a uma publicação com aviso de conteúdo começa atrás do mesmo
  aviso. Editar uma publicação marcada como sensível mantém a marcação. A
  marcação não pode ser removida pelo Babble (a API de edição do Mastodon só a
  transporta em um sentido, e o compositor não tem controle para isso); remova-a
  pela interface web do servidor, se precisar.
- Uma colagem cujo conteúdo inteiro é um link para uma publicação anexa a
  publicação como citação em vez de inserir o link; o aviso informa isso, e
  desfazer desanexa a citação e devolve o link como texto.

## Wallabag

O plugin opcional Wallabag só informa o login depois que as credenciais chegam
ao chaveiro do sistema, e só informa a saída depois que a exclusão delas
funciona. Uma gravação inicial que falha deixa a sessão anterior intacta. Se
gravar um token de atualização rotacionado falhar, as gravações pendentes
param e o login explica a falha do chaveiro; ele não afirma que as credenciais
antigas, já inutilizáveis, continuam sendo um login duradouro.

## Mantendo tudo em ordem

- Mais de uma conta, mesmo em servidores diferentes.
- Filtros, silenciamentos, bloqueios, domínios bloqueados e pedidos de
  seguimiento do lado do servidor.
- Denunciar contas e publicações.
- Edição de perfil.
- Coleções (recomendações de contas selecionadas) no Mastodon 4.6+.
- Um painel de administração para moderadores (ele pede permissões de
  administração à parte, só quando você o abre).

## Uma observação sobre recursos versionados

Alguns recursos exigem um servidor recente, e o Babble os esconde em vez de
mostrar algo que falharia:

- **Coleções** exigem Mastodon 4.6+.
- **Abas do perfil** (Destaques / Mídia) exigem Mastodon 4.6+; o texto
  alternativo do seu avatar e do cabeçalho exige 4.6.1+.
- **Timelines de links do Explorar** exigem Mastodon 4.3+.
- **Timelines públicas restritas** — os feeds local, federado, de hashtag e de
  links em alta que um servidor pode fechar para a maioria das contas —
  exigem 4.5+, e respeitam a permissão de papel "View live and topic feeds".

Onde um feed existir em um servidor mais antigo, ou o servidor não disser nada,
o Babble o trata como aberto. Veja
[Compatibilidade com a API do Mastodon](mastodon-compat.md) para a lista
completa e o raciocínio por trás dela.
