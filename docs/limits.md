# Limites

Esta página lista o que o `docaudit` não faz e os comportamentos que você
precisa conhecer antes de confiar num resultado.

## O que não faz

- **Tabela como células.** A tabela sai como linhas. As células vêm
  separadas por ` | ` quando o leitor `vlm` leu a tabela, e sem separador
  quando a leitura foi da [etapa barata](glossary.md#etapa-barata). `Result.records()` junta em fileiras
  as linhas lado a lado, e em blocos as fileiras vizinhas, só pela posição
  das caixas. Não há coluna, cabeçalho nem célula mesclada. Montar a tabela
  a partir disso fica com quem usa a biblioteca.
- **Extração de campos por esquema.** A biblioteca devolve texto com a
  origem de cada [trecho](glossary.md#trecho). Ela não preenche um esquema de campos. Um valor
  extraído fica ligado à caixa do trecho, e não a uma caixa menor.
- **Confiança por palavra.** O trecho é a linha, ou a região, e a confiança
  é a média dela.
- **Carimbos lidos pelo leitor por região.** O detector de layout descarta
  por padrão as regiões rotuladas como texto lateral, rodapé, nota de
  rodapé, cabeçalho, imagem, número de folha e carimbo (`DROP_DEFAULT`). O
  leitor `vlm` não as lê. As linhas delas ficam da leitura barata, quando o
  OCR (reconhecimento óptico de caracteres) barato as leu.
- **Rotação do conteúdo.** O `/Rotate` do arquivo é aplicado, e o PP-OCR lê
  em pé a página digitalizada de lado ou de cabeça para baixo
  (`Chunk.turn`). O [leitor caro](glossary.md#leitor-caro) e o leitor de
  pixels de `confirm=` veem em pé a página que a leitura barata leu girada.
  Na cascata barata e em `Document.reread`, os outros leitores veem a imagem
  como ela é: o Tesseract e o leitor `vlm` não giram a página.
- **O giro é da linha.** Na folha de cabeça para baixo, o rodapé carimbado
  depois da digitalização segue em pé, com `turn=0`, e o corpo sai com
  `turn=180`. A tarja vertical da margem é de través na folha e leva o giro
  dela. A linha curta lê quase igual nos dois sentidos e segue o giro da
  folha: o carimbo em pé de poucos caracteres sai lido de cabeça para baixo.
  Quem agrupa as linhas por conta própria usa `Chunk.as_read()`: a
  caixa de uma linha girada segue no sistema da imagem.
- **A folha invertida sob um timbrado em pé fica em pé.** A decisão começa
  pelas linhas deitadas mais largas. Quando elas são um cabeçalho ou um
  carimbo em pé e bem lido, a página não é relida girada, e o corpo
  invertido não é lido, curto ou longo. As linhas dele ficam em
  `Page.unread_lines`, e `Result.review()` lista a página com `unread_lines`
  quando são a maioria.
- **A página inclinada não é endireitada.** Só os quatro giros de um quarto
  de volta são tratados.
- **O identificador partido em duas linhas só sai quando confere.** O CPF, o
  CNPJ e o número de processo que quebram depois de um separador são juntados
  à linha seguinte na ordem de leitura. Se a junção falha a verificação, o
  valor não sai e a página não recebe sinal: a linha seguinte pode ser de
  outra coluna. O que quebra no meio de um grupo de dígitos não é juntado.
  O espaço ao lado do separador, como `529.982.247- 25`, segue a mesma regra.
- **O número sem pontuação e sem rótulo não é um identificador.** Onze dígitos
  soltos podem ser um CPF, um telefone ou um protocolo, mesmo quando o dígito
  verificador fecha. Sem o rótulo ao lado, o valor não sai e a página não
  recebe sinal. Depois de `CPF` ou `CNPJ`, qualquer pontuação vale.
- **A linha detectada e não lida não tem texto.** O manuscrito, a cópia
  fraca e a foto deixam caixas em `Page.unread_lines`, quando o leitor é o
  PP-OCR. Quando são a maioria da página, `Result.review()` a lista com
  `unread_lines`; o texto só vem de um leitor caro que a leia. O Tesseract e
  o leitor `vlm` não informam essas caixas.
- **A linha barata que o leitor caro não cobre fica no resultado.** Depois da
  leitura cara da página inteira, sai a linha barata que divide o lugar com
  uma linha cara. A que cai no vão entre duas linhas caras fica, mesmo sendo
  um fragmento: ninguém a releu. Numa página sem camada de texto, é assim
  que a tarja da margem sobrevive a um leitor que a descarta. Com camada, a
  linha da tarja vem dela, com `stamps=`, e entra no lugar da linha lida
  nos pixels, em qualquer leitor. Na página que nenhum dos dois lê, como uma
  tabela densa em letra miúda e baixa resolução, o leitor caro devolve
  poucas linhas, e os fragmentos da leitura barata ficam quase todos.
  `Result.read_by()` diz quais leitores deram linhas à página, e
  `Chunk.source` diz de qual veio cada uma.
- **Consistência entre páginas.** Os sinais veem uma página por vez.
  Conferir que o número do processo é o mesmo em todas as páginas exige
  olhar o documento inteiro. Para isso não há gancho além de uma política
  própria.
- **Tipo de cada [peça](glossary.md#peca).** `Result.pieces()` agrupa as páginas seguidas com a
  mesma [tarja](glossary.md#tarja). A tarja é achada na camada de texto, nos formatos de
  `stamps=`
  ([Tarja e folha de outro sistema](recipes/stamps.md)). Na digitalização sem camada de
  texto, a tarja está só nos pixels, e `Page.stamp` fica `None`. Na digitalização com camada
  de OCR, a tarja que só a camada oculta traz não conta: vale a desenhada à vista. Com
  `trust_layer="always"`, a da camada oculta também vale. Dizer se a peça é
  petição, decisão ou certidão fica com quem lê.
- **Exportação além de JSON e Markdown simples.** Não há DocTags, HTML de
  documento nem formato de layout.
- **Hierarquia de seções.** O texto sai como linhas na ordem de leitura, com
  um cabeçalho por página. Não há título, seção nem árvore do documento.
- **Manuscrito.** Os leitores da cascata leem texto impresso. Numa página
  manuscrita, todos eles erram muito, e o PP-OCR maior não muda isso. As
  verificações continuam valendo para o que foi lido, mas quase nada sai com
  a forma de um campo, e uma página sem valor `failed` não foi conferida.
- **Foto de celular.** A página fotografada, com perspectiva, sombra e dobra,
  é lida com mais erro que a digitalizada. O Tesseract cai muito mais que o
  PP-OCR nesse caso. Com `confirm=` no Tesseract, a
  [releitura](glossary.md#releitura-por-outra-familia) de uma foto tende a
  não trazer nem o mesmo valor inválido nem um válido no lugar. A página
  segue então para o leitor caro. O PP-OCR maior não lê a foto melhor que o
  padrão.
- **Idioma por página.** O idioma do OCR é um só por chamada.
- **API assíncrona.** `process()` é síncrono. Num servidor assíncrono,
  rode-o numa thread ou num processo à parte.

## Comportamentos conhecidos

- **O valor que perde a forma não é verificado.** Uma verificação só olha o
  texto que casa com a forma impressa do campo. Um CNPJ que a leitura
  devolveu sem a barra, um `R$` lido como `R5`, um número de processo que
  sumiu de uma tarja inclinada: nenhum casa e nenhum vira entidade. Nenhum
  sinal dispara por eles, e a página não é encaminhada. Uma página sem valor
  `failed` não é uma página conferida. Quem precisa de um campo em toda
  folha confere a presença dele com `Result.entities` e `Page.stamp`.
- **Dois valores em reais lidos certo falham.** O primeiro é o número com
  ponto decimal sozinho na linha, como a taxa `0.50` de uma tabela
  digitalizada. O segundo é o valor com espaço entre os grupos de milhar
  logo depois do `R$`, como `R$ 1 234,56`. Os dois têm a forma da troca que
  os leitores de pixels fazem, e nada na forma os separa dela. A página vai
  ao leitor caro, e o valor pode sair `failed`.
- **Duas famílias podem errar igual.** A
  [releitura por outra família](glossary.md#releitura-por-outra-familia)
  toma o mesmo valor inválido nas duas leituras como erro impresso no
  documento. Isso não vale quando os dois leitores fazem a mesma troca. O
  caso conhecido é a vírgula decimal de uma tabela digitalizada, lida como
  ponto. A [verificação](glossary.md#verificacao) declara a troca em
  `Check.alike`, e das prontas só o valor em reais declara uma, a do ponto
  decimal. Na página em que um valor que falha é dessa troca, o mesmo valor
  inválido não decide. A página segue [encaminhada](glossary.md#encaminhar)
  ao [leitor caro](glossary.md#leitor-caro), e a
  [entidade](glossary.md#entidade) sai sem `printed`, salvo quando o valor
  está em texto composto. Sem `strong=`, a página fica com a leitura barata.
  Fica descoberta a troca igual que nenhuma verificação declara. Ela sai com
  o motivo `erro do documento` e com `printed`, e a página não vai ao leitor
  caro. A biblioteca também não sabe que motor escreveu a
  [camada de OCR](glossary.md#camada-de-ocr) embutida. Ela conta como outra
  família, salvo a que o Tesseract escreveu, quando a linha que falhou veio
  dele.
- **O carimbo sobre um valor impresso pode virar erro do documento.** Um
  carimbo desenhado por cima do texto mistura as duas tintas, e as duas
  famílias podem ler a mesma mistura como o mesmo valor inválido. A
  releitura toma isso como erro impresso no documento: o valor sai com
  `printed`, e a página não vai ao leitor caro. Hoje não há sinal categórico
  que separe esse caso.
- **OCR escrito com tinta conta como texto composto.** Numa digitalização com
  camada de OCR, a linha desenhada à vista por cima da imagem conta como
  composta: é como o tribunal põe a tarja e a folha. Um programa que escreva
  o próprio OCR com tinta visível sobre a imagem teria as linhas dele
  tomadas como composição, e o erro delas como erro do documento. Nada na
  linha separa os dois casos.
- **Um valor errado pode passar no dígito verificador.** O dígito prova que
  o valor é possível, não que é o impresso. No CPF e no CNPJ, que escrevem o
  resto 10 como 0, a troca de um só dígito passa em alguns casos. No número
  de processo, em módulo 97, nenhuma troca de um dígito passa, mas duas
  trocas podem passar. O estado `confirmed` é evidência forte, não prova.
- **Um servidor `vlm` local ausente interrompe o documento.** Quando a
  conexão é recusada num servidor da própria máquina, o leitor levanta
  `ConnectionError`. O servidor não está lá, e repetir não o traz. Num
  servidor [externo](glossary.md#externo), a mesma recusa é uma falha passageira.
- **`VLM(retries=)` repete as falhas passageiras, em qualquer servidor.**
  O 429, o 5xx, o tempo esgotado e a conexão caída são repetidos `retries`
  vezes. Depois disso a página falha e fica com a leitura barata. O padrão
  é `0`. Com `cache`, a segunda execução retoma do que já foi lido.
- **Uma resposta cortada no teto de tokens falha a página.** É o caso de
  um modelo que entra em laço de repetição. A página fica com a leitura
  barata.
- **O leitor `vlm` inventa valores na página que ninguém lê.** Diante de
  uma cópia ilegível, um modelo de linguagem completa o padrão que espera:
  devolve uma tabela limpa, com números em sequência, que não estão na
  folha. Um identificador inventado pode fechar o próprio dígito
  verificador. A recusa da linha cara só age quando a leitura barata tem um
  valor válido a perder, e nessa página ela não leu nada. O `layout=` reduz
  a invenção na página legível e não a impede na ilegível. Um OCR de pixels
  como leitor caro devolve quase nada nessa página. Com o `vlm`, confira
  contra outra leitura todo valor que só ele trouxe:
  [`Entity.also_read_by`](concepts/provenance.md#a-ocorrencia-de-um-valor-e-o-que-a-sustenta)
  vem vazio nele, e `Result.review()` lista a página com `one_reading`. A
  marca só alcança o valor que uma verificação conhece. O código inventado
  numa tabela não é ocorrência: ele sai em `Chunk.unconfirmed`, a posição de
  cada número da linha que nenhuma linha barata do lugar trazia. O texto
  inventado que não é número não é comparado.
- **O leitor `vlm` sem detector devolve a página como um trecho só.** A
  caixa cobre a página inteira, a página tem uma referência só em
  `Result.refs()`, e `Document.crop` dessa caixa é a página inteira. Um
  trecho por recorte vem com `reread="region"`. Um trecho por região vem com
  o detector no próprio leitor, `VLM(layout=PPDocLayout())`. O `layout=` de
  `process()` não divide a página que o `vlm` lê.
- **A releitura por região faz um [recorte](glossary.md#recorte) por valor que falhou.** Uma
  página com muitos valores inválidos custa muitas chamadas ao leitor caro.
  O recorte é justo, sem folga em volta. O que o leitor caro devolve é o
  que estava dentro da caixa das linhas que falharam. Um OCR de pixels lê
  esse recorte pior que a página inteira, porque usa o que está em volta
  da linha; com ele, a releitura da página traz mais valores.
- **O elemento fixo depende da repetição e só vê o que a execução leu.**
  Uma página só, ou um documento sem linha repetida no mesmo lugar, não tem
  elemento fixo. Um carimbo que só uma página tem, dentro do cabeçalho,
  deixa o resto do cabeçalho dessa página sem marca. O cabeçalho e o rodapé
  de um formulário pré-impresso contam como elementos fixos.
- **O motor do PP-OCR muda a leitura.** Com `engine="auto"`, o motor sai do
  extra instalado, e o OpenVINO e o ONNX Runtime não devolvem as mesmas
  linhas em toda página. Duas execuções só se comparam com o mesmo motor:
  fixe `engine=` no leitor, e confira o motor em `Result.run.versions`.
- **O leitor caro não prova erro do documento.** Numa página relida pelo
  leitor caro, o mesmo valor inválido nele e no leitor barato não vira
  `Entity.printed`: as linhas do leitor caro ficam fora dessa comparação.
  Só a releitura por `confirm=`, de outra família, e a camada de OCR provam.
- **A folha depende do elemento fixo.** `Page.folha` procura o carimbo nas
  linhas marcadas como [elemento fixo](glossary.md#elemento-fixo), e a marca
  depende das outras páginas. Numa execução de uma página só, a folha fica
  `None`. Sem carimbo na camada de texto, vale o carimbo lido nos pixels, e
  então a folha depende do leitor que leu a página.
- **`Folha.in_sequence` também só vê o que a execução leu.** A sequência é
  a diferença entre a folha e o índice da página que mais páginas têm. Ela
  não sabe qual trecho é o auto. Com `pages=` só sobre uma cópia juntada com
  numeração própria, a numeração da cópia sai na sequência. Um anexo com mais
  páginas que o trecho do auto na execução fica com a sequência. Com dois
  trechos do mesmo tamanho no topo, nenhuma folha segue.
- **A cópia é reconhecida só quando as formas são as mesmas.** Uma linha
  horizontal com letra a mais ou a menos desfaz a cópia. É o caso do carimbo
  de juntada novo e do ruído de outra digitalização. A página original de uma
  cópia com uma linha a mais sai inteira como elemento fixo, corpo inclusive.
- **Páginas cujas linhas com letra só diferem nos números contam como
  cópia.** São as folhas seguidas de uma planilha de cálculo. Se só elas
  trazem o cabeçalho, e outra página da leitura não o traz, nada nelas é
  elemento fixo, e a folha não sai.
- **A linha de um modelo repetido que só varia nos números pode ser elemento
  fixo.** Basta que esteja na sequência a partir do alto ou do pé, sem linha
  própria entre ela e a borda. O total no pé de um demonstrativo é marcado.
  Uma citação de folha nessa linha, como `conforme fls. 45`, pode virar
  `Page.folha`.
- **Numa página lida de lado, os blocos da
  [ordem por layout](concepts/cascade.md#ordem-de-leitura-por-layout) vêm
  da página deitada.** Com `layout=`, os blocos, os rótulos e a ordem entre
  os blocos vêm da imagem, e não da leitura. Dentro de cada bloco, as
  linhas saem na ordem da página em pé.
- **A repetição compara o lugar na imagem.** A mesma linha numa página em
  pé e numa página lida de lado não conta como repetida, e os
  [elementos fixos](concepts/cascade.md#os-elementos-fixos-da-pagina) não a
  veem.
- **A página lida de lado custa duas leituras.** Quando a maioria das
  linhas detectadas é mais alta que larga, o PP-OCR lê a página de novo,
  girada, e fica a leitura com mais linhas deitadas.
- **A página mal lida paga a sonda da meia-volta, e a de cabeça para baixo
  paga duas leituras.** Quando a maioria das linhas deitadas mais largas não
  lê em pé com nota alta, o PP-OCR as reconhece de novo em meia-volta,
  primeiro duas e depois as outras. Se a maioria lê melhor assim, a página é lida de novo girada, e as duas
  leituras são comparadas linha a linha. A página em pé bem lida não paga
  nada a mais.
- **Uma página nato-digital paga o OCR de cada raster que nenhuma camada
  leu.** O leitor de pixels lê o recorte de cada um, com a folga
  `RASTER_MARGIN` em volta, e os recortes que se tocam viram um só. Ficam de
  fora os rasters menores que `process(min_raster_fraction=)`. A página sem
  raster não paga nada.
- **Um servidor `vlm` local sem `served=` é consultado uma vez.** Na
  primeira vez que a versão de saída é pedida, o leitor pergunta ao
  servidor qual modelo ele serve. Num servidor externo, `served=` é
  obrigatório.
- **O que a estrutura do PDF não vê.** Quando há texto no desenho, conta
  como lido o corpo em contornos de glifo feitos só de retas, e o trecho
  curto em contornos. O contrário também acontece: um gráfico de pizza ou
  um mapa sem texto por cima, com muitos caminhos curvos, vai aos pixels.
  Ver [Substrato](concepts/substrate.md#o-que-a-estrutura-nao-ve).
