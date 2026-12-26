# Origem e cache

Cada [trecho](../glossary.md#trecho) do resultado diz de onde veio: a
página, a caixa, o leitor e a ordem de leitura. O resultado inteiro diz com
que leitores e versões foi feito. O cache guarda as leituras com uma chave
que muda sempre que a leitura pode mudar.

## O que cada trecho carrega

```python
import docaudit

result = docaudit.process("documento.pdf", cheap=["text_layer"])
pages = {p.index: p for p in result.pages}
for c in result.chunks:
    dims = pages[c.page].dimensions
    px = c.bbox.to_pixels(dims.width_px, dims.height_px)
    print(c.page, px, c.source, c.confidence, c.reading_order, c.text[:50])
```

**O texto como lido.** `Chunk.text` é o que o leitor devolveu, sem
correção. A camada de texto sai em NFC, a forma composta do Unicode. As
verificações procuram a forma impressa num texto em que hífens, espaços e
formas de largura total tipográficos viram ASCII. Essa troca não muda a
posição de nenhum caractere.

**Caixas normalizadas.** A [caixa](../glossary.md#caixa) vai de 0 a 1, com
origem no canto superior esquerdo. Ela não guarda pixels. Uma caixa em
pixels só tem sentido junto do DPI em que a página foi renderizada, e esse
par se separa na primeira serialização. `to_pixels()` e `from_pixels()`
convertem na borda, onde o DPI ainda está à mão. O formato está em
[Campos do resultado](../response/fields.md#chunk).

**Identificador por conteúdo.** O `Chunk.id` é determinístico. O mesmo
documento, com os mesmos leitores, gera os mesmos identificadores, com ou
sem cache e em qualquer máquina. Entram no hash:

- o hash do documento e o DPI;
- o índice da página, porque um documento pode ter duas páginas de bytes
  idênticos;
- a caixa e o leitor;
- o texto inteiro, porque dois trechos podem ocupar a mesma caixa no mesmo
  motor, como uma célula e a linha que a contém.

Nenhum pixel entra: o documento e o DPI já determinam a renderização.

## A execução

`Result.run` diz com que política, leitores e argumentos o resultado saiu.
Em `Run.versions` está a versão de cada leitor que leu alguma linha: pesos,
motor, dispositivo, idioma e prompt. A chave é o `source` do trecho.

A versão fica ao lado do identificador, e não dentro dele. Assim a citação
de uma linha sobrevive a uma troca de pesos que não mudou a leitura. Com o
PDF e o `Result` em JSON guardados, a leitura pode ser refeita, e qualquer
recorte sai de novo de `Document.crop`. Ver
[Guardar a leitura para treinar](../recipes/training-pairs.md).

## A leitura que saiu

Quando a releitura por outra [família](../glossary.md#familia) ou o
[leitor caro](../glossary.md#leitor-caro) substitui uma linha
por outro texto, a linha que saiu fica em `Result.others`, com `replaced`,
ao lado da que entrou. Ficam ali também:

- a releitura recusada no lugar de uma linha que falha, ao lado da linha
  que continuou;
- numa digitalização com camada de OCR, a linha da camada que lê outro
  valor em reais, com `check` e `value`.

Duas coisas saem sem deixar linha em `Result.others`:

- a linha mal decodificada fora das caixas do leitor caro, que é lixo por
  definição;
- a linha cara recusada longe de um valor que falhou. Ela aparece em
  `RoutingDecision.steps` e em `spent.lines_strong_rejected`.

## O que o arquivo diz de si

`Result.document` traz o produtor, as datas, a versão do PDF, as
assinaturas declaradas e quantas vezes o arquivo foi gravado.
`Page.hidden_fonts` traz as fontes do texto escondido de cada página.

Esses campos provam menos do que parecem:

- O `producer` é de quem gravou o arquivo por último, e não de quem o
  criou. Um PDF dividido em páginas por uma ferramenta de tribunal ou de
  raspagem sai com o nome dessa ferramenta. Sai sem assinatura, e às vezes
  sem data e sem `/ID`. `saves` e `identifier_changed` são o rastro dessa
  regravação.
- As fontes do texto escondido sobrevivem à divisão. Elas dizem qual motor
  escreveu a camada de OCR de uma digitalização, sem que a biblioteca nomeie
  motor nenhum. O Tesseract deixa `GlyphLessFont`; um montador de PDF deixa
  as fontes base do PDF. Com `GlyphLessFont`, a camada não é outra família
  para uma linha que o Tesseract leu, e não a relê.
- A assinatura é lida como o arquivo a declara, sem conferir a
  criptografia.

O que esses campos dizem com segurança vai no sentido oposto. Um documento
inteiro, assinado e com `saves` igual a 1 chegou como saiu de quem o
emitiu.

## Cache

`ModelCallCache` guarda a leitura de cada página por cada leitor. Guarda as
duas etapas, a releitura por outra família e a detecção de layout.

```python
from pathlib import Path

import docaudit
from docaudit import ModelCallCache

cache = ModelCallCache(Path(".cache/docaudit.sqlite"))
result = docaudit.process("documento.pdf", cache=cache)
```

Sem caminho, o cache grava em `calls.sqlite` dentro de
`DOCAUDIT_CACHE_DIR`, ou de `~/.cache/docaudit` sem a variável. Vários
processos do sistema operacional podem partilhar o mesmo arquivo.

A chave tem estes componentes:

| componente | por quê |
|---|---|
| hash do documento, índice da página, DPI | a entrada: juntos determinam os pixels |
| caixa do recorte, quando o leitor lê um, e o giro, quando o leitor vê a imagem girada | um recorte, ou a mesma imagem em pé, é outra leitura |
| nome do leitor | quem leu |
| `output_version` do leitor | pesos, idioma, prompt e formato do que ele produz |
| digest do esquema de `Chunk` | a forma do que está guardado |

Nenhum pixel entra na chave. Consultar o cache não custa uma renderização,
e a camada de texto continua sem renderizar. Duas páginas de bytes
idênticos não partilham a entrada, porque o índice da página entra.

A versão e o digest evitam a falha silenciosa. Sem eles, uma entrada gravada
num formato continuaria sendo lida depois de o formato mudar, e o Pydantic
preencheria o que falta com o valor padrão. O digest sai dos campos do
próprio `Chunk`, e por isso muda sem que alguém precise lembrar de
atualizá-lo.

O cache guarda o texto dos documentos em claro. O cuidado com o arquivo
está em [Segurança dos dados](../security.md#o-que-fica-no-disco).

## A ocorrência de um valor e o que a sustenta

Cada valor achado é uma ocorrência (`Entity`) com identidade própria,
`Entity.id`, estável entre leituras que dão as mesmas linhas. `Entity.key` é o
valor só com letras e dígitos: duas ocorrências do mesmo valor têm a mesma
chave, e `Result.occurrences(entity)` devolve as outras.

`Result.evidence(entity)` lista os fatos do resultado que sustentam ou
contradizem a ocorrência, sem modelo:

| `kind` | o fato |
|---|---|
| `check` | a regra do campo, com redundância, confere ou falha |
| `composed_text` | o valor veio do texto composto: a camada de texto de uma página que não é digitalização com camada de OCR, ou a linha desenhada à vista sobre uma digitalização |
| `other_reading` | outra leitura do mesmo lugar: outra família, o leitor caro, a camada de OCR |
| `same_page` | o mesmo valor na mesma página, por outra fonte: a tarja, pelo texto, e o corpo, por um leitor |
| `same_document` | o mesmo valor em outra página |
| `near_miss` | outro valor do mesmo campo, na mesma página e por outra fonte, a até `NEAR_MISS_DISTANCE` caracteres: indício de leitura errada de um dos dois |
| `near_confirmed` | num valor que falha a regra com redundância, outro valor do mesmo campo, em outra página, que confere a regra a até `NEAR_MISS_DISTANCE` caracteres. A proximidade é um fato, não um veredito: dois identificadores distintos também podem estar próximos |

Numa digitalização com camada de OCR, a camada conta como leitura de um motor.
A exceção é a linha desenhada com tinta por cima da imagem (`Chunk.inked`): a
tarja e o carimbo de folha que o tribunal põe na digitalização, com texto
exato. O número da tarja dá `composed_text`, e o mesmo número no corpo, lido
dos pixels, dá `same_page` com a tarja. A tarja que só a camada oculta traz
foi lida dos pixels de uma cópia, e segue como leitura de um motor.

**Quem mais leu o valor.** `Entity.also_read_by` traz os outros leitores que
leram o mesmo valor no mesmo lugar, pela chave. O valor em reais é comparado
pelos dígitos do número inteiro, linha a linha, como em `Chunk.unconfirmed`.
O símbolo da moeda não é o valor, e o `R$` que um leitor lê `RS` não muda o
número. O pedaço de um número maior não é outra leitura do valor: o `50` de um
protocolo não confirma `R$ 50`. Entram a linha barata que o
leitor caro substituiu, mesmo quando saiu com o mesmo texto, a camada de OCR, a
releitura de `confirm=` e a linha recusada do leitor caro. Cada um deles
aparece em `evidence` como `other_reading` que concorda. Vazio quer dizer que
só o leitor da linha leu o valor ali.

O campo importa no valor sem redundância, como o valor em reais e a data:
nenhuma regra o prova, e um leitor por modelo de linguagem devolve valores com
cara de leitura na página que não consegue ler. `Result.review()` lista com
`one_reading` a página em que o leitor caro trouxe um valor assim sem que
outro leitor o lesse. O valor com dígito verificador que confere não entra: a
regra o prova.

A ocorrência e a linha usam a mesma regra para o valor em reais, e não os
mesmos leitores. `Chunk.unconfirmed` compara só com as linhas baratas que
saíram do lugar. `Entity.also_read_by` conta também a camada de OCR e a
releitura de `confirm=`: um valor pode ter outro leitor na ocorrência e o
número dele seguir em `unconfirmed` na linha. Nos outros campos, como a data,
a comparação é pela chave no texto junto de cada leitor, e o pedaço de um
número maior ainda conta.

Três limites. O leitor que devolve a página como um bloco só tem no lugar dele
todas as linhas baratas da página, e ali o mesmo lugar é a página inteira. Dois
leitores da mesma família erram juntos: a lista traz os nomes, e quem chama
sabe quais são de famílias diferentes. E o campo só existe nos valores que uma
verificação conhece: o número sem forma própria, como um código numa tabela,
não é ocorrência. Esse fica na linha, abaixo.

### O valor que só a linha substituída trazia

O dígito verificador prova o valor, e não a linha. A linha barata pode trazer
um CNPJ certo e o resto mal lido; a linha do leitor caro que entra no lugar
dela, o resto certo e o CNPJ sem um dígito. Trocar uma linha pela outra perde
uma das duas coisas.

O texto fica o do leitor caro. O CPF, o CNPJ ou o número CNJ que confere na
linha que saiu, e que nenhuma linha da página traz, sai como entidade
`confirmed`. `Entity.from_replaced` diz o leitor da linha que saiu, `chunk_ids`
aponta a linha que entrou no lugar, e a linha que saiu está em
`Result.others`, com `replaced`:

```python
for entity in result.entities:
    if entity.from_replaced is not None:
        gone = next(
            o.reading
            for o in result.readings(entity)
            if o.replaced and entity.is_in(o.reading.text)
        )
        print(entity.kind, entity.value, entity.from_replaced, gone.text, gone.bbox)
```

`gone` é a linha que saiu, inteira: o texto, a caixa e o leitor. Quem extrai
valores do texto das linhas, e não de `Result.entities`, a acrescenta por
conta própria, como linha à parte.

A página aparece em `Result.review()` com `two_readings`: dois leitores
discordam num valor que o dígito prova. O valor em reais não tem dígito
verificador, e o da linha que saiu não vira entidade.

Três consequências de o valor não estar no texto da linha:

- `Result.cited()` não confere a citação deste valor nas linhas de
  `chunk_ids`: o texto delas não o traz.
- `Result.verification()` pode contar o mesmo valor impresso duas vezes, uma
  `failed`, da linha que entrou e o leu errado, e uma `confirmed`, desta
  entidade. São duas leituras, e é isso que `two_readings` aponta.
- O valor só sai quando nenhuma linha da página o traz conferido. Se ele
  também está em outra linha da página, a ocorrência da linha que saiu não
  volta.

### O número que só um leitor leu

A linha que o leitor caro pôs no lugar da leitura barata diz o que as linhas
que saíram dali traziam. `Chunk.also_read_by` tem os leitores delas, e
`Chunk.unconfirmed` a posição, no texto da linha, de cada número que nenhuma
delas trazia:

```python
for chunk in result.chunks:
    for begin, end in chunk.unconfirmed or ():
        print(chunk.page, chunk.text[begin:end], chunk.also_read_by)
```

São três casos. Com `also_read_by` vazio, nenhum outro leitor leu nada naquele
lugar, e todo número da linha tem uma leitura só. Com leitores em
`also_read_by` e `unconfirmed` vazio, todo número da linha foi lido também.
Com os dois preenchidos, outro leitor leu ali e não trouxe aqueles números.
Na linha barata, `unconfirmed` é `None`: ela não foi comparada com outra
leitura.

Um número é uma sequência de dígitos com os separadores entre eles, sem
espaço. A comparação é pelos dígitos do número inteiro: o pedaço de um número
maior não confirma um número curto. Não há corte por tamanho. Um número de um
ou dois dígitos, como `12`, aparece em tanta linha que a concordância dele
vale pouco, e quem chama decide a partir de que tamanho olha.

É o que alcança a tabela que um leitor por modelo de linguagem inventa na
página ilegível: os códigos dela não são ocorrências, e saem todos em
`unconfirmed`. O texto que não é número não é comparado.

É uma lista, e não um veredito. A tarja repete o mesmo número em toda página
de um processo, e duas páginas dela não são duas fontes: quem chama decide o
que basta.

**Páginas seguidas e janelas.** O id de uma ocorrência não depende de quais
páginas foram lidas juntas: um documento lido em janelas, com `pages=`, dá os
mesmos ids que lido inteiro. Por isso os resultados de várias janelas se
juntam pela chave, fora da biblioteca. Dentro de um resultado, `occurrences` e
`same_document` só veem as páginas daquela leitura. Um valor que começa numa
página e termina na seguinte não é juntado: cada página é casada sozinha.
