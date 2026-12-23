# Changelog

Formato: [Keep a Changelog](https://keepachangelog.com/1.1.0/).
Versionamento: [SemVer](https://semver.org/lang/pt-BR/): o maior sobe quando
algo público quebra, o menor quando algo entra, o último numa correção.
Antes da 1.0.0, a API pode mudar numa versão menor.

<!-- --8<-- [start:versoes] -->
## [Não lançado]

### Corrigido

- O PP-OCR e o detector de layout desligam a telemetria dos motores, que vem ligada por padrão. O
  ONNX Runtime enviava eventos de uso à Microsoft, e o OpenVINO enviava um evento ao ser importado.
  Ao importar `docaudit.backends.ppocr` ou `docaudit.backends.layout`, a biblioteca define
  `ORT_DISABLE_TELEMETRY=1` e impede o import de `openvino_telemetry`. Um valor de
  `ORT_DISABLE_TELEMETRY` já definido fica como está. Um motor que o programa importou antes já
  iniciou com a telemetria ligada.

- PP-OCR com `engine="openvino"`: as threads de inferência não ficam mais presas aos primeiros
  núcleos da máquina. No Linux o OpenVINO prende por padrão; com vários processos na mesma máquina,
  cada um com poucas threads, todos disputavam os mesmos núcleos e o resto ficava parado. Medido com
  12 processos de 2 threads num nó de 16 núcleos: 634 ms por inferência do detector com as threads
  presas, 80 ms soltas. O texto lido não muda.

## [0.1.0.dev7] - 2026-12-01

### Adicionado

- `Entity.from_replaced`: o valor conferido pelo dígito que só uma linha substituída trazia sai como
  entidade. O leitor caro põe a linha dele no lugar da linha barata; quando a que saiu trazia um
  CPF, CNPJ ou número CNJ que confere e nenhuma linha da página o traz, o valor sumia de
  `Result.entities`. O texto da página não muda: fica a leitura do leitor caro. A entidade aponta a
  linha que entrou no lugar, diz em `from_replaced` o leitor da linha que saiu, e a página entra em
  `Result.review()` com `two_readings`. O valor em reais, sem dígito verificador, fica de fora.

## [0.1.0.dev6] - 2026-12-01

### Corrigido

- A linha da camada que entra no lugar da leitura por pixels só troca os pedaços dela: linhas no
  mesmo sentido e na mesma fileira. Uma linha da camada com a caixa de um bloco, como a tarja que
  a camada de OCR de uma digitalização junta ao texto ao lado, apagava as linhas do corpo lidas
  pelo leitor caro dentro dela. Na `0.1.0.dev5` isso alcança a digitalização lida com
  `trust_layer="always"` e relida pelo leitor caro, com `stamps=` pedido.

## [0.1.0.dev5] - 2026-12-01

### Adicionado

- `StoredRead`, de `docaudit.backends.stored`, serve as linhas já guardadas de qualquer leitor,
  sem ler a página e sem nada sair da máquina. Quem chama diz em `lookup` onde estão as linhas de
  cada página, nas coordenadas da página inteira, como `Result.chunks` as traz. Na página
  relida num recorte ou girada, as linhas voltam ao recorte e ao giro da vista. Sem linhas
  guardadas, a cascata segue para o leitor seguinte.
- `RegionView.from_page` leva uma caixa da página ao recorte, como o leitor o vê: o inverso de
  `to_page`.

### Alterado

- `process()` sem `stamps=` não procura tarja, e sem `gazettes=` não procura cabeçalho de diário.
  A tarja e o diário são de um sistema ou de um órgão, e a biblioteca não adivinha qual. Saem
  `DEFAULT_STAMPS` e `DEFAULT_GAZETTES`, e `stamps_of` e `gazettes_of` passam a exigir os formatos.
  `STAMP_FORMATS` e `GAZETTE_FORMATS` seguem com todos os formatos pelo nome. A folha `fls. N` e as
  entidades padrão não mudam.
- A tarja e o cabeçalho de diário saem da camada de texto de cada página, uma vez, antes de qualquer
  leitor. Valem as linhas em que a leitura confia: na digitalização com camada de OCR, só as
  desenhadas à vista, a menos que `trust_layer="always"`. As linhas da tarja, do diário e do carimbo
  de folha entram no resultado em qualquer página, no lugar das linhas dos pixels.
- `StampFormat.pattern` aceita uma tupla de expressões, as partes da tarja. A tarja vale com um
  casamento de cada parte em linhas vizinhas no desenho da página, em qualquer ordem. O formato de
  uma expressão só continua valendo. `"e-saj"` lê as duas ordens das linhas da tarja.
- A camada de texto de uma página é lida uma vez por execução.

### Removido

- `AzureRead` e o módulo `docaudit.backends.azure`. O pacote não traz o cliente de nenhum
  fornecedor: o leitor de um serviço pago é uma classe de quem chama, com o contrato `Reader`.
  `StoredRead` continua servindo a leitura guardada de qualquer leitor.

### Corrigido

- A tarja não depende mais de quem leu o corpo da página. Na página relida inteira pelo leitor
  caro, a tarja lida pelos pixels perdia o número do processo, e a ordem de leitura separava ou
  invertia as linhas dela. `Page.stamp` sai da camada de texto antes dos leitores.
- Na página copiada de outro processo, com duas tarjas, vale a do processo, desenhada por último, em
  qualquer leitura. Duas tarjas na mesma margem não misturam a assinatura de uma com a conferência
  da outra.
- A tarja do e-SAJ cuja linha da assinatura termina com o carimbo de folha (`... . fls. 8`) casa.
- O raster que a camada de texto deixa sem ler vai a cada leitor seguinte até um devolver linhas. Antes,
  só o primeiro tentava: um `StoredRead` sem a página, ou um leitor que falhava, deixava o corpo da
  digitalização sem leitura, com a página só com a tarja.

### Ao subir da 0.1.0.dev4

Para quem lê a tarja ou o diário sem pedir o formato:

- A tarja do e-SAJ: `process(..., stamps=["e-saj"])`. O nome `"e-saj-conferencia-antes"` não
  existe mais: `"e-saj"` lê as duas ordens das linhas.
- O cabeçalho de diário: `process(..., gazettes=["dje-sp", "municipal-ano-edicao",
  "municipal-ano-numero"])`, ou só os que os seus documentos trazem.
- Na digitalização com camada de OCR, a tarja que só a camada oculta traz não conta mais. Para
  contá-la, leia com `trust_layer="always"`.

Para quem usa o `AzureRead`:

- Leve o leitor para o seu código: uma classe com `name`, `external = True`, `output_version` e
  `read`, como em `docs/writing-a-reader.md`, na seção "Um leitor de serviço externo". Ela entra
  em `strong=` como instância.
- Guarde as linhas que o leitor devolve, e não a resposta do serviço: um leitor que envolve o seu e
  grava o que ele devolve, como em `docs/how-to/stored.md`. Releia com `StoredRead`.
- Uma resposta do serviço já guardada vira linhas no seu código, com `Chunk.make` e a caixa
  normalizada da linha. Depois disso, ela também é relida com `StoredRead`.

## [0.1.0.dev4] - 2026-11-27

Esta versão não tem tag. Quem a usa a fixou pelo commit `dad638e`. A `0.1.0.dev5` a contém.

### Adicionado

- `Chunk.also_read_by` e `Chunk.unconfirmed`: a linha que o leitor caro pôs no lugar da leitura
  barata diz quais leitores tinham linhas ali e a posição de cada número dela que nenhuma dessas
  linhas trazia. Alcança o número sem forma própria, como o código de uma tabela, que não é
  ocorrência. A comparação é pelos dígitos do número inteiro, sem corte por tamanho.

- `Entity.alike` diz, num valor `failed`, que a falha é a troca que leitores de famílias
  diferentes fazem igual, como o ponto no lugar da vírgula decimal de um valor em reais.
  `FailsCheck(check, alike=False)` faz o sinal deixar de contar essa falha: a página que só a tem
  fica na etapa barata, e o valor segue `failed`. O padrão não muda.

- `Entity.also_read_by` traz os outros leitores que leram o mesmo valor no mesmo lugar: a linha
  barata que o leitor caro substituiu, a camada de OCR, a releitura de `confirm=` e a linha
  recusada do leitor caro. `Result.evidence()` lista cada um como `other_reading` que concorda,
  inclusive a linha barata que saiu com o mesmo texto, que não deixava registro. O valor em
  reais é comparado pelos dígitos do número inteiro, como em `Chunk.unconfirmed`: o `R$` lido
  como `RS` por um dos leitores não separa duas leituras do mesmo número, e o pedaço de um
  número maior não confirma um valor curto.
- `Result.review()` ganha o motivo `one_reading`: o leitor caro trouxe um valor sem
  redundância que nenhum outro leitor leu no lugar. É o caso do valor que um leitor por modelo
  de linguagem inventa na página ilegível. Nada sai do resultado, e o texto não muda. A marca
  só alcança o valor que uma verificação conhece.

- `Page.unread_lines` traz a caixa de cada linha que o PP-OCR detectou e não leu. A página em
  que elas são mais que as linhas lidas aparece em `Result.review()` com o motivo novo
  `unread_lines`. A folha manuscrita, a cópia fraca e a digitalização que o reconhecedor não
  soube ler voltavam com poucas linhas ou nenhuma, sem marca. `RoutingDecision.incomplete` não
  muda de sentido: segue dizendo que um leitor falhou.
- O sinal `UnreadLines` entra em `DEFAULT_SIGNALS`: a política `evidence` encaminha ao leitor
  caro a página com mais linhas detectadas do que lidas. Com `EvidenceRouter([EmptyRead(),
  UnreadLines()])` e um teto em `Budget`, só a página que a leitura barata não leu vai a um
  leitor externo.
- `Chunk.as_read()` dá a caixa como a linha é lida, em pé. Quem agrupa ou ordena as linhas por
  conta própria precisa dela na página lida girada: `bbox` segue no sistema da imagem, e as
  linhas de uma folha de cabeça para baixo estão nele de baixo para cima.
- `AzureRead`, de `docaudit.backends.azure`, lê uma página pelo modelo de leitura do Azure AI
  Document Intelligence, só com a biblioteca padrão. É um leitor externo: `process()` exige
  `allow_external=True`. Devolve uma linha por trecho, com a caixa no sistema da imagem, o giro
  de cada linha e a confiança da palavra mais duvidosa dela. Conta as páginas enviadas e, com
  `price_per_page`, os dólares. A chave recusada interrompe o documento; as outras falhas do
  serviço são da página, que fica com a leitura barata. Com `on_result`, entrega o
  `analyzeResult` de cada página inteira a quem o guarda, e `lines_of` monta as linhas de um
  resultado guardado sem chamar o serviço.
- `Read`, de `docaudit.types`, é o que um leitor devolve quando sabe o que deixou sem ler: a
  lista das linhas, com as caixas sem leitura em `unread`. Uma lista comum continua valendo.

- `Chunk.inked`: se a linha da camada de texto está desenhada com tinta, sem imagem por cima.

- `Result.evidence(entity)` lista os fatos do resultado que sustentam ou contradizem uma
  ocorrência: a regra do campo, o texto composto, as outras leituras do mesmo lugar, o mesmo valor
  por outra fonte na mesma página e em outras páginas, e um valor vizinho a poucos caracteres. Cada
  fato é um `Evidence`, com a fonte e as linhas. É uma lista, e não um veredito.

- `Entity.id` é a identidade de cada ocorrência de um valor, estável entre leituras que dão as
  mesmas linhas, e a propriedade `Entity.key` é o valor só com letras e dígitos.
  `Result.occurrences(entity)` devolve as outras ocorrências do mesmo valor: o número do processo
  na tarja de cada página e no corpo, por exemplo.

- `Check.valid_only`: uma forma fora da pontuação padrão que conta só quando a regra confere. O
  `CPF` a usa para o ponto ou a barra lidos no lugar do hífen, `529.982.247.25`: se os dígitos
  fecham, é o CPF; se não fecham, é outro número e não sai. Como a forma com rótulo, entra em
  `Result.entities` e não encaminha a página.

- `Result.review()` diz, por página, os motivos para uma pessoa olhar: um leitor que falhou, um
  valor que falha a regra, o erro que outra família repete e a linha lida de dois modos. São fatos
  do resultado, sem limiar. `Result.readings(entity)` dá as outras leituras das linhas de um valor.
  Quem usava a biblioteca refazia essas duas junções por fora.
- `Result.schema_version` diz a versão do formato do JSON, e o esquema da versão corrente está em
  `docs/response/result.schema.json`. A versão sobe quando um campo sai, muda de tipo ou muda de
  sentido; um campo novo com padrão não a muda. Um JSON gravado antes de o campo existir é lido
  como da versão 1.

- `form_of` e `within`, de `docaudit.process`, `page_bounds`, de `docaudit.pdf`, e `turned`, de
  `docaudit.backends.ppocr`, são nomes públicos. São regras da cascata que uma medição precisa
  repetir sem copiar: a forma que iguala duas linhas de elemento fixo, o que conta como lido numa
  região, a caixa de um objeto do PDF em coordenadas da página e o recorte que o reconhecedor girou.

- `Page.gazette` traz o cabeçalho de diário oficial da página: a edição, a data, o ano, o caderno
  e a página da edição. Três formatos (`GazetteFormat`) vêm por omissão: o Diário da Justiça
  Eletrônico de São Paulo e duas formas de diário municipal; `process(gazettes=)` troca ou desliga.
  Páginas da mesma edição trazem a mesma `edition`, o que dá a unidade de publicação de um diário.

### Alterado

- O PP-OCR lê em pé a página digitalizada de cabeça para baixo. Ele reconhece de novo, em
  meia-volta, as linhas deitadas mais largas; se a maioria lê melhor assim, lê a página girada e
  compara as duas leituras linha a linha. `Chunk.turn` aceita `180`, e o giro é da linha: o
  rodapé carimbado em pé sobre a folha invertida segue com `0`, e a tarja vertical da margem
  leva o giro da folha. A linha curta, que lê quase igual nos dois sentidos, segue o giro da
  folha. A página em pé bem lida não paga a sonda. O `output_version` do `ppocr` sobe, e o cache dele é relido.
- `SCHEMA_VERSION` passa a `"2"`: `turn` ganha o valor `180`. `Page.unread_lines` é campo novo
  com padrão. Um JSON gravado sem `schema_version` continua lido como da versão 1.
- A releitura por outra família (`confirm=`) mostra ao leitor de pixels a página com o giro
  da leitura barata. O Tesseract lia como lixo a página que a barata tinha lido de lado ou de
  cabeça para baixo, e nunca confirmava um valor nela.
- `Result.records()` agrupa as linhas de cabeça para baixo em fileiras e blocos, na ordem em
  que são lidas, e nunca na mesma fileira de uma linha em pé.
- A política `evidence` encaminha mais páginas: as do sinal `UnreadLines`. Quem passa a
  própria lista de sinais não muda.

- Numa digitalização com camada de OCR, a linha desenhada à vista por cima da imagem é texto
  composto (`Page.composes`): a tarja e a folha do tribunal dão `composed_text`, e o valor delas
  que falha sai com `printed="text_layer"`. A camada oculta segue como leitura de um motor. O
  `output_version` de `text_layer` sobe, e o cache dele é relido.

- O teto de páginas de `Budget` é aplicado depois da releitura por outra família. A releitura roda
  em toda página que uma verificação encaminhou, e a página que ela explica não gasta o teto. Com
  um teto curto, `Entity.printed` passa a cobrir toda página encaminhada, e o leitor caro recebe
  as primeiras páginas que ficaram sem explicação. A releitura lê mais páginas do que lia com teto.

- A documentação de `reread="region"` diz a quem o recorte serve: ao leitor que cobra pela área
  da imagem. Com um OCR de pixels em `strong=`, a releitura da página inteira traz mais valores,
  e o exemplo do guia passa a usar um modelo de visão e linguagem.

### Removido

- `RENAVAM` sai de `docaudit.policies` e de `IDENTIFIERS`. Onze dígitos depois do rótulo casavam
  outros números em documentos reais, e o dígito verificador único não bastava para separar o
  falso positivo. Quem o usava declara a própria `Check`, como em `docs/how-to/checks.md`.

### Corrigido

- A linha barata sai quando está no mesmo lugar de uma linha do leitor caro, nos dois sentidos:
  o centro dela numa caixa cara, ou o centro de uma linha cara na caixa dela. Com um leitor caro
  que devolve linhas, e não blocos, a linha barata que atravessava duas colunas tinha o centro no
  vão entre elas e ficava no resultado, ao lado da leitura que a substituía.

- Com `reread="region"`, o pedaço da linha vizinha que o leitor caro devolve junto com a linha
  relida não entra mais no resultado. O recorte de uma linha leva a borda das vizinhas; fica só
  o que cruza a altura do meio da linha pedida.

- O valor em reais sem `R$` e com ponto decimal, `4.329.30`, não casa mais o número logo depois de
  `nº` nem o seguido de hífen ou barra e dígito: `Proc. nº 533.505.49-00` é um número de processo,
  e saía como valor que falha a regra.

- O valor em reais seguido de vírgula e espaço casa, como na prosa de uma decisão:
  `R$ 1.552.710,35, atualizado até`. Só a vírgula seguida de letra ou dígito impede o casamento.

- O valor em reais com a parte inteira de um dígito lida como letra, `R$ G,06`, casa e falha a
  regra. Basta um dígito em qualquer parte do valor.

- Na página com `/Rotate` de 90 ou 270 graus, as linhas da camada de texto saem na ordem em que a
  folha foi escrita, e `reading_order` segue essa ordem.

### Ao subir da 0.1.0.dev2

Para quem guarda as linhas de uma leitura e relê o mesmo documento.

O `id` de uma linha sai do documento, da página, da caixa, do leitor e do texto, e essa receita
não muda: a linha lida igual tem o mesmo `id`. O texto, a caixa e o `id` mudam em três casos:

- A página digitalizada de cabeça para baixo é lida em pé: o texto dela é outro, com mais linhas.
  A linha sai com `turn=180` e a `bbox` segue no sistema da imagem. Quem ordena ou agrupa as
  linhas pela caixa lê essa página de baixo para cima: use `Chunk.as_read()`, ou
  `Result.records()`, que já a trata.
- O carimbo ou a linha do raster que ficava atrás de uma linha diagonal da camada, como a marca
  d'água de uma cópia, passa a ser lido.
- Na camada de texto, o carimbo de folha impresso de lado junto de duas tarjas verticais da
  margem sai no fim da tarja vizinha dele, e não da outra.

O que muda sem mexer na linha:

- `Chunk.furniture` marca menos linhas. A página juntada duas vezes saía inteira como elemento
  fixo, corpo inclusive, e o corpo dela volta a ser corpo. Quem separa o elemento fixo vê esse
  texto de novo.
- `Folha.in_sequence` passa a `False` em duas sequências de folha empatadas. O número lido é o
  mesmo.
- Alguns valores saem `well_formed` em vez de `confirmed`: a data com dia da semana, o CNPJ com
  letra e o valor por extenso sem número entre parênteses. Numa digitalização com camada de OCR,
  o valor que falha na tarja ou na folha desenhada à vista sai com `printed="text_layer"`. Uma
  contagem de estados ou de `printed` por página muda com eles.
- Com `strong=` ou `confirm=`, a política `evidence` encaminha mais páginas, pelo sinal
  `UnreadLines`.
- Os `output_version` de `ppocr` e de `text_layer` sobem, e um cache gravado antes é relido.

## [0.1.0.dev3] - 2026-11-13

### Corrigido

- A página e a cópia dela não provam o elemento fixo uma da outra. Duas páginas com o mesmo
  conjunto de formas nas linhas horizontais com letra são cópia; a linha vertical da margem fica
  fora da comparação. A peça juntada duas vezes marcava a página inteira, corpo e valores
  inclusive. Quando todas as páginas lidas são cópia umas das outras, a regra não vale.
- Leituras erradas que saíam `confirmed` ou corrigidas:
  - `DATE_WEEKDAY` não tem redundância: o dia da semana se repete a cada sete dias, e a data que
    confere sai `well_formed`.
  - O CNPJ com letra que confere sai `well_formed`; só o numérico sai `confirmed`.
  - O valor por extenso sem número entre parênteses sai `well_formed`.
  - A releitura de outra família só conserta um valor sem prova quando mantém, na mesma
    posição, cada dígito que a leitura barata leu.
  - A linha do leitor caro recusada por perder um valor vai a `Result.others`, com o campo e o
    valor, e aparece em `Document.doubts()`.
- Leituras certas que falhavam, e texto que sumia:
  - `pagou Cr$ 1.000.` não falha: o ponto final da frase não é parte do número.
  - O espaço entre grupos do valor em reais só falha logo depois do `R$`: duas células vizinhas,
    `3` e `150,00`, não falham.
  - A linha da camada escrita em diagonal, como a marca d'água de uma cópia, não esconde as
    linhas do raster embaixo dela.
  - O cache guarda se o leitor pediu os pixels, e não se a vista já estava renderizada.
  - Com `layout=`, a página lida de lado sai, dentro de cada bloco, de cima para baixo.
  - Uma letra só não é tarja vertical.
  - Duas sequências de folha empatadas deixam todas as folhas fora da sequência.

### Alterado

- A regra do número sem `R$` segue a verificação marcada com `Check.bare`, e não a identidade de
  `AMOUNT_BRL`. Quem passa `entities=` sem uma verificação `bare` fica sem ela.
- A camada oculta escrita pelo Tesseract não confirma o que o Tesseract leu: não é outra família.
- A documentação diz o que o código faz: a receita de tarja redige pela posição do valor, o teto
  do leitor caro, a página que o leitor caro recusa com `all_strong`, a camada de OCR que não é a
  leitura por padrão, e o carimbo e a folha que seguem `stamps=` e `folhas=`.

### Adicionado

- `Check.unproven`, `Check.proves` e `Check.bare`; `TesseractOCR.layer_font`;
  `DrawnLine.slanted`, `PageView.drawn_lines()` e `PageView.requests`.

## [0.1.0.dev2] - 2026-11-08

### Corrigido

- A linha da camada de texto cuja palavra hifenizada continua noutra coluna, ou depois de
  outra linha, sai em duas linhas, cada uma com a caixa dela. A junção do pdfium fazia uma
  caixa que atravessava a coluna. Muda o id desses trechos.
- Em `Result.records()`, a linha que cobre duas linhas que não se tocam, como uma célula mesclada
  ou uma tarja vertical, fica numa fileira sozinha. Ela juntava a tabela inteira numa fileira.
- O pacote volta a construir num commit depois de uma tag `.devN`: a versão é a da tag mais o
  commit (`0.1.0.dev1+g<commit>`).

### Alterado

- A documentação passa a ter tutorial, guias, explicação e referência separados, um glossário,
  instalação por plataforma, problemas comuns e a página de versões. `Record` e `Piece` são
  exportados por `docaudit`.

## [0.1.0.dev1] - 2026-11-08

### Adicionado

- `MojibakeText`, o sinal da camada de texto decodificada com a codificação errada, no extra
  `mojibake` (ftfy). Fora de `DEFAULT_SIGNALS`.
- `RoutingDecision.seconds`: os segundos de cada etapa em cada página.
- `PPOCR` e `PPDocLayout` com `threads=None` seguem os núcleos disponíveis ao processo quando
  são menos que os da máquina (`cpuset` de contêiner).
- `Result.records()`: as linhas de cada página em fileiras e blocos, só pela posição das
  caixas, com `Record.text` e `Record.tabular`. `Result.pieces()`: as páginas seguidas com a
  mesma tarja, por `Stamp.code`.
- `Budget.max_seconds`: o teto de tempo a partir do qual o leitor caro não começa página nova.
- `process(min_raster_fraction=)`: o piso de área abaixo do qual um raster de uma página
  nato-digital não vai ao leitor de pixels. Padrão `0.0`, o comportamento de antes; o valor não
  está calibrado.
- `PPOCR(det=)`: um detector ONNX próprio, com o hash no nome e na versão de saída.
- `VLM(retries=)`: repete a chamada que o servidor recusou por carga, que esgotou o tempo ou
  cuja conexão caiu. Num servidor fora da máquina, a recusa esgotada é falha da página, e o
  documento segue.
- `StampFormat.tz`: o fuso do tribunal, que torna `Stamp.at` ciente do fuso. Sem ele, a hora
  fica como impressa.
- Um leitor `vlm` com o mesmo detector de `process(layout=)` reaproveita os blocos já detectados
  da página, em vez de detectar de novo.

### Alterado

- A licença passa de Apache-2.0 para MPL-2.0. Cada arquivo fonte traz o aviso do Anexo A.
- O leitor caro não prova mais erro do documento: `Entity.printed` sai só da camada de
  texto ou da releitura por outra família (#7).
- `docaudit` exporta `Run`, `Region` e `Layout`, que já eram parte de `Result` e de
  `process(layout=)`.
- O classificador do pacote passa de Pre-Alpha para Alpha, como o README diz.

### Corrigido

- `pixels_of` destrói o bitmap do pdfium sob o lock e devolve, em cinza, uma cópia que não
  aponta para o buffer dele.
- Em ARM64, o OpenCV fica abaixo de 4.14: o `resize` das versões 4.14 e 5.0 lê além da
  imagem e derruba o processo (#8).
- O workflow de documentação instala o pacote, que o mkdocstrings importa, e o de
  publicação só segue a partir de uma tag `v*`.

## [0.1.0.dev0] - 2026-11-05

A primeira versão, em desenvolvimento. O pacote lê documentos digitalizados em português do
Brasil, confere a leitura com regras que o documento permite checar e devolve cada trecho
com a página, a caixa e o leitor de origem.

- Leitores: camada de texto, Tesseract, PP-OCR (ONNX Runtime ou OpenVINO) e um servidor
  compatível com a API da OpenAI (`vlm`); detector de layout `PPDocLayout`.
- Políticas `all_cheap`, `all_strong` e `evidence`; releitura por outra família com
  `confirm=`; teto de páginas em `Budget`.
- Doze entidades padrão com estado `confirmed`, `well_formed` ou `failed`, e `Check` para
  campos próprios.
- `Result.to_markdown(annotated=True)` e `Result.cited` para um agente; `Document` e
  `Doubt` para uma sessão; `visualize` para a imagem com as caixas.
- Cache de leituras em SQLite; nada sai da máquina sem `allow_external=True`.

[Não lançado]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev7...HEAD
[0.1.0.dev7]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev6...v0.1.0.dev7
[0.1.0.dev6]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev5...v0.1.0.dev6
[0.1.0.dev5]: https://github.com/hugohonda/docaudit/compare/dad638e...v0.1.0.dev5
[0.1.0.dev4]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev3...dad638e
[0.1.0.dev3]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev2...v0.1.0.dev3
[0.1.0.dev2]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev1...v0.1.0.dev2
[0.1.0.dev1]: https://github.com/hugohonda/docaudit/compare/v0.1.0.dev0...v0.1.0.dev1
[0.1.0.dev0]: https://github.com/hugohonda/docaudit/releases/tag/v0.1.0.dev0
<!-- --8<-- [end:versoes] -->
