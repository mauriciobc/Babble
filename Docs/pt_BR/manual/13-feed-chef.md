# 13 — Feed Chef: timelines de receita

> **Documento:** `BABBLE-MAN-001` — capítulo 13 — v1.2 — aprovado
> **Software descrito:** Babble 0.5.0 · **Data:** 2026-12-23 · **Pai:** [Manual do Usuário do Babble](README.md)

`Feed Chef` é uma timeline contínua, construída a partir de receitas que você desenha, mantida atualizada e ordenada do seu jeito. Diferente do `Catch Up`, que olha para trás no que você já segue, ela continua preparando publicações novas por meio de uma *receita* sob o seu controle.

## 13.1 O que é

Uma **receita** tem três partes:

1. **Pantry** (despensa) — de onde vêm as publicações: `Home`, `Local`, `Federated`, ou uma das suas listas, com hashtags para incluir ou excluir, e uma **janela da primeira carga** (`First Load Window`) de 1 a 12 horas.
2. **Diet** (dieta) — o que uma publicação precisa passar: palavras bloqueadas, regras de mídia, texto alternativo, sensibilidade, tom, um tamanho mínimo, ou só quem você segue.
3. **Kitchen** (cozinha) — como as publicações que passam são ordenadas e equilibradas: engajamento, atualidade, assuntos em alta, um limite por pessoa ou servidor, e agrupamento de publicações semelhantes.

O resultado é uma timeline contínua, não um instantâneo congelado. Você pode fixar várias receitas na barra lateral, editá-las, pré-visualizá-las e compartilhá-las.

O Feed Chef é **opcional**. Preferências → Timelines → Sidebar → `Feed Chef` liga ou desliga. Quando está desligado, o Babble não o carrega de jeito nenhum: sem entradas na barra lateral, sem trabalho em segundo plano e sem requisições de rede por causa dele. Desligar fecha as páginas abertas na hora; a memória do código é liberada depois de reiniciar.

## 13.2 Criar uma receita

**Objetivo:** montar uma timeline do Feed Chef só sua.

**Pré-condições:** você está com a conta conectada, e o `Feed Chef` está ligado nas Preferências.

1. Abra `Feed Chef` na barra lateral (ou a lista de receitas que ele mostra quando você ainda não tem nenhuma).
2. Escolha `New Recipe`, depois um modelo ou `Blank Recipe`.
3. No construtor de receitas, ajuste a despensa, a dieta e a cozinha. O construtor conta as publicações correspondentes conforme você muda.
4. Opcionalmente clique em `_Preview` / `_Preview Recipe` para ver uma amostra do resultado sem salvar.
5. Salve a receita.

**Resultado:** a receita aparece na lista do Feed Chef e pode ser aberta como timeline.

**Se der errado:** uma receita que não puder ser salva mostra `Could not save the recipe`. A pré-visualização nunca grava a receita; fechar o construtor sem salvar descarta as mudanças (`Your changes to this recipe will be lost.`).

## 13.3 Ler a timeline de uma receita

Abra uma receita na lista do Feed Chef, ou no lugar fixado na barra lateral.

- Uma publicação mostra o selo `Popular` quando a nota dela fica estritamente acima do 90º percentil das notas positivas daquela página. Um empate nessa linha não dá selo a ninguém.
- Um **nível de calor** (`Heat Level`: `Cool`, `Warm`, `Hot`, `Fire`) esconde uma fração exata das publicações mais quietas e sempre deixa pelo menos quatro. Uma página mais curta avisa que o corte foi aparado.
- A cada cinco minutos, enquanto a timeline está na tela, o Feed Chef procura publicações novas: as que valem a pena esperam atrás de uma pílula (como `3 New Posts Worth Seeing`) em vez de mexer na página.
- Com uma **janela da primeira carga** definida na despensa da receita, abrir a timeline volta ao longo da janela: as publicações mais recentes aparecem na hora, e as mais antigas chegam em segundo plano conforme são preparadas, na ordem da receita. Se você já rolou a página, o feed preparado espera atrás da pílula de publicações novas até você pedir.
- `_Why This Post?` em uma publicação abre `Why This Post?` e explica por que ela foi mantida ou removida naquele preparo.
- `Kitchen Report` resume os preparos recentes daquela receita. A nota é a de duas partes em [13.8](#138-como-uma-receita-ordena-as-publicações).
- `More _Like This` em uma publicação foca a timeline nas hashtags e palavras dela (`Showing more like %s`).
- Abrir uma receita de novo mostra a lista que você viu por último, a partir de uma cópia que o Babble guarda no seu computador por até seis horas.

Tudo o que o Feed Chef registra para essas explicações fica **no seu computador**. Você pode limpar esse histórico de auditoria no Feed Chef sem apagar as receitas. O mesmo vale para as contagens de atividade que o Feed Chef guarda sobre as suas timelines (quantas publicações chegam e quão quentes estão as hashtags); limpar o histórico de auditoria também as remove.

## 13.4 Recarregar uma timeline de receita

**Objetivo:** trazer o que é mais novo sem perder as publicações que já estão na tela.

**Pré-condições:** a timeline de uma receita está aberta.

1. Puxe a página para baixo no topo, ou pressione **Ctrl+R** ou **F5**.
2. Espere: as publicações que você tem ficam onde estão, com um indicador de progresso sobre o topo da lista.
3. Leia a lista que volta: as publicações que você tinha e as que chegaram são ordenadas juntas pela receita.

**Resultado:** a timeline tem as publicações que tinha antes, mais as que passaram pela receita desde então, na ordem que a receita dá a elas agora. Uma publicação para a qual a receita não tinha lugar em um preparo anterior pode voltar, porque todas as publicações que ela já buscou são ordenadas de novo. Uma publicação que estava na tela continua na lista mesmo quando o nível de calor, o agrupamento de publicações semelhantes ou o limite por pessoa ou servidor agora a deixariam de fora; a dieta, `Only People I Follow` e os filtros da sua conta continuam valendo, então uma publicação que eles recusam é removida. Um recarregamento sem nada novo ainda ordena a lista de novo, porque a receita pode ordenar as mesmas publicações de outro jeito. Quando você recarrega, o Babble diz `No new posts`; uma publicação retida que volta para a tela não é contada como publicação nova. `Load Older Posts` continua do mesmo lugar de antes do recarregamento, não do topo da nova ordem.

`Automatic Refresh` em Preferências → Timelines não vale para uma timeline de receita. A verificação própria dela, a cada cinco minutos, só oferece publicações novas atrás da pílula; ela nunca reordena a lista. Só um recarregamento seu faz isso.

Um recarregamento mantém até 1.000 publicações no cache salvo. Quando é preciso liberar espaço, as publicações que não estão na tela saem primeiro do conjunto salvo, das mais antigas para as mais novas. Se todas as 1.000 estiverem na tela e chegarem publicações novas, o Babble mantém as antigas na memória e as ordena junto com as novas; ele não remove uma publicação que o leitor pode ver e espera a lista voltar a 1.000 ou menos para salvar esse conjunto maior. `Group Similar Posts` olha para até 500 publicações de um recarregamento: as que estão na tela primeiro, depois o resto na ordem em que a lista as tem; uma publicação que o agrupamento não olhou nunca é escondida por ele.

Uma receita que você deixa e abre de novo parte da cópia que o Babble guardou no seu computador. Uma lista com mais de cinco minutos é recarregada em silêncio assim que abre, para que uma cópia velha não fique na tela como estava: o indicador de progresso pode aparecer, mas o Babble não anuncia nem mostra uma notificação por um resultado que você não pediu. Uma lista mais nova abre como está. Editar a receita prepara do zero e descarta essa cópia, exceto quando a edição é só um novo nome.

**Se der errado:** as publicações que você tem ficam exatamente como estavam, e uma mensagem (`Could not refresh this recipe`) oferece `_Try Again`; nada é removido, nada é reordenado, e `Load Older Posts` continua do lugar em que estava. Quando só uma hashtag incluída ou a busca do More Like This falha, o resto do recarregamento entra, e a falha fica registrada no log daquele preparo.

## 13.5 Fixar, compartilhar e importar

**Fixar.** Em uma timeline de receita, use `Pin to Sidebar` / `Unpin from Sidebar` como em qualquer outro lugar.

**Compartilhar.** `Share Recipe` (ou `S_hare Recipe`) abre um diálogo com o link de compartilhamento e, quando a receita é pequena o bastante, um QR code. Nesse diálogo, `_Copy Link` copia o link; uma receita grande demais para QR code avisa e ainda deixa copiar o link. No menu da lista de receitas, `_Copy Share Link` copia o mesmo link sem abrir o diálogo.

**Importar.** Abrir um link do Feed Chef pergunta antes de gravar qualquer coisa: `Import Recipe?` / `Import “%s” into this account?`, com `_Import`. Se já existir uma receita da mesma identidade, o Babble pergunta `Replace Recipe?` primeiro. Nada é importado até você confirmar.

## 13.6 Desligar o Feed Chef

**Objetivo:** impedir que o Feed Chef use memória ou a rede.

1. Abra Preferências → Timelines → Sidebar.
2. Desligue `Feed Chef` (subtítulo: *"Recipe timelines; uses more memory and network. Turning it off closes its pages now and frees the rest after a restart"*).

**Resultado:** o Feed Chef some da barra lateral, as páginas abertas fecham, e ele não faz mais requisições. Depois que você reinicia o Babble, o código dele também deixa de ficar na memória.

## 13.7 Resumo

| Pergunta | Resposta |
|---|---|
| Em que isso difere do Catch Up? | O Catch Up é um olhar ranqueado para trás no Início, congelado como instantâneo. O Feed Chef é uma receita ao vivo que você desenha. |
| Onde eu desligo? | Preferências → Timelines → Sidebar → `Feed Chef`. |
| Um recarregamento perde as publicações que eu já tenho? | Não. Ele as mantém e acrescenta o que é mais novo; só a sua dieta, o `Only People I Follow` e os seus próprios filtros podem remover alguma. |
| Compartilhar envia a receita para servidores do Babble? | Não. O link codifica a receita; a importação pergunta antes de gravá-la em uma conta. |
| Onde ficam os logs de “por que esta publicação”? | Só no seu computador. |

## 13.8 Como uma receita ordena as publicações

Uma receita ranqueia cada publicação como o produto de quatro pesos.

- **Engajamento** é `ln(1 + reações + conexão) + 0.5`. As reações são um favorito × 1, um impulsionamento × 2.5 e uma resposta × 1.5. O bônus de conexão, para alguém que você segue, é o valor do controle dividido por 25 e somado dentro desse logaritmo, então 50 pontos gravados contam como duas reações. Uma publicação sem reações ainda tem o peso pequeno 0.5.
- **Atualidade**, quando `Favor Fresh Posts` está ligado, é uma meia-vida hiperbólica sem piso. Na metade do esmaecimento o peso é um meio, e uma publicação antiga conserva um peso positivo pequeno. Ela não zera uma publicação.
- **Assuntos em alta**, quando `Boost Trending Topics` está ligado, multiplicam por no máximo 2.
- O sentimento, quando `Favor Positive Posts` está ligado, é o quarto peso.

**Calor.** `Hide the Least Engaging` esconde uma fração exata das notas mais baixas (Warm 50%, Hot 75%, Fire 90%). A contagem é limitada para a página manter pelo menos quatro publicações; uma página mais curta avisa que o corte foi aparado. Preparos antigos baixavam o nível em degraus.

**Popular.** O selo vai para uma publicação cuja nota fica estritamente acima do 90º percentil das notas positivas daquela página. Quando cerca de um décimo da página empata na nota mais alta, ninguém recebe o selo.

**Publicações novas que valem a pena.** A cada cinco minutos, com a timeline na tela, uma publicação nova é oferecida atrás da pílula quando a qualidade dela sem atualidade fica estritamente acima do percentil 90 das publicações na tela. Sem publicação com nota na tela, ou quando todas as notas são iguais, nada é oferecido a menos que uma publicação nova seja estritamente maior.

**Um foco.** `More Like This` casa uma palavra da publicação com um termo do foco quando a sobreposição de Jaccard dos conjuntos de trigrama de caracteres é de pelo menos um meio. Um final compartilhado como “ing”, sozinho, não é um casamento.

**Publicações semelhantes.** O agrupamento divide a página em `k` grupos, com `k` em torno de um décimo das publicações e nunca mais que cinco, e mantém pelo menos quatro publicações quando a página as tem. Menos de duas publicações não são agrupadas.

**A despensa.** Duas cópias da mesma publicação, inclusive um impulsionamento dela, são uma publicação. A cópia com o id mais novo fica; a outra é descartada.

**O Kitchen Report.** O alcance é a parte das publicações exibidas que receberam um favorito, um impulsionamento ou uma resposta. Uma publicação sem nenhum não conta. A profundidade é a média, sobre as publicações que receberam, de `min(ln(1 + q) / ln(51), 1)`, em que `q` é o peso das reações vezes a atualidade, sem piso. A profundidade fica completa em `q` de 50 ou mais. O índice de engajamento é metade alcance e metade profundidade, e é 0 quando nenhuma publicação exibida recebeu uma reação. A nota da receita é `0.4 ×` a parte das publicações que cumpriram as regras, mais `0.1 ×` a média dessa verificação, mais `0.5 ×` o índice. Num preparo toda publicação exibida já cumpriu as regras, então a nota é `0.5 + 0.5 ×` o índice. Excelente começa em 0.85, bom em 0.70, moderado em 0.55, e abaixo disso é ruim. Uma página sem reações marca 0.50 e é ruim.

Uma mudança sugerida da receita só é mantida quando você reage claramente mais às publicações que ela mostra.
