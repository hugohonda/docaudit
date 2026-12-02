# Contribuindo

<!-- --8<-- [start:corpo] -->
## Ambiente

Só o [uv](https://docs.astral.sh/uv/) é obrigatório. Ele resolve o Python e as
dependências; não há passo de `activate`.

```bash
git clone git@github.com:hugohonda/docaudit.git
cd docaudit
uv run just setup     # o ambiente do lock e os hooks do commit
```

O `just` vem do `uv.lock`, como ruff, pyright, ty, pytest, prek e o mkdocs:
nada a instalar além do uv. `just` sem argumento lista as receitas.

O extra `tesseract` precisa do binário no sistema:

```bash
brew install tesseract tesseract-lang                 # macOS
sudo apt-get install tesseract-ocr tesseract-ocr-por  # Debian ou Ubuntu
```

## Antes de abrir um PR

```bash
uv run just ci             # o mesmo que o check obrigatório da CI
```

O rótulo `ci:completo` no PR acrescenta as outras versões do Python, o macOS e
a integração com o Tesseract (`just full` no laptop): ponha-o no PR que mexe em
dependência, leitura de PDF, leitor ou versão do Python. Fora da CI ficam os
testes `real`, que baixam um PDF da rede; vale rodá-los antes de mexer em
leitura ou em substrato:

```bash
uv run just test-all
```

Os testes marcados com `real` baixam um PDF público na primeira execução e o
guardam em `tests/real/.pdfs`. Sem rede, eles pulam. Para reaproveitar um cache
entre clones, aponte `DOCAUDIT_TEST_CACHE` para um diretório seu:

```bash
export DOCAUDIT_TEST_CACHE=~/.cache/docaudit-tests
```

## Medir uma mudança

Uma mudança em leitura de PDF, em leitor ou em tarja, folha e diário se decide
com as mesmas páginas lidas antes e depois. `bench/measure.py` mede o pacote do
interpretador que o chama, e `bench/compare.py` compara duas medidas:

```bash
git worktree add ../antes main && (cd ../antes && uv sync --locked --all-extras)
../antes/.venv/bin/python bench/measure.py pdfs/ -o antes.json --stamps e-saj
uv run python bench/measure.py pdfs/ -o depois.json --stamps e-saj
uv run python bench/compare.py antes.json depois.json --strict
```

A comparação conta, por substrato, as páginas em que a tarja, a folha e o
diário ficaram iguais, apareceram, sumiram ou trocaram, as que perderam linhas
e as que perderam um valor conferido pelo dígito. Soma também as entidades por
campo e estado, as leituras da camada, as renderizações e os segundos por
etapa. Os contadores decidem. O relógio varia com a carga da máquina.

Uma amostra ao acaso de documentos sai quase toda nato-digital, e um defeito que só
aparece na digitalização passa sem ser visto. `--per-substrate N --seed S`
sorteia até N páginas de cada substrato. Meça com as opções de quem usa a
biblioteca: `--options arquivo.py` lê o dicionário `OPTIONS` de um arquivo
seu, com os leitores como instância.

A saída traz o nome de cada arquivo medido e não entra no repositório. O
código, a documentação, o commit e o PR não citam o dado medido: nem o
arquivo, nem a origem dele, nem quem usa a biblioteca.

## Um leitor novo

Ver [Escrever um leitor](https://hugohonda.github.io/docaudit/writing-a-reader/). Um leitor novo herda
`ReaderContract` de `tests/support` e fornece a fixture `reader`.

## Convenções

As convenções de código, idioma e prosa estão em [AGENTS.md](https://github.com/hugohonda/docaudit/blob/main/AGENTS.md) e valem
igualmente para contribuições humanas. As duas que mais surpreendem quem chega:

- Identificadores em inglês, docstrings e comentários em português.
- Um campo que nada produz não entra. Tipo, campo, membro de enum e parâmetro
  entram no commit que os preenche e os lê, não antes.

## Documentação

```bash
uv run just serve
```

Sobe em <http://127.0.0.1:8000> com recarga automática. A referência de API é
gerada das docstrings. `mkdocs build --strict` roda na CI, então uma referência
quebrada falha o build em vez de produzir página com buraco.

<!-- --8<-- [end:corpo] -->

## Versionamento

A versão sai da tag do git. A primeira versão é `0.1.0.dev0`, com a tag `v0.1.0.dev0`.
Enquanto o pacote estiver em desenvolvimento, as versões seguem em `0.1.0.devN`.
Um commit entre duas tags tem a versão da tag anterior mais o commit, como
`0.1.0.dev1+g3b1d331`: o número diz de que tag partiu, e o sufixo, o commit. Depois, o
pacote fica em `0.y.z` enquanto a API mudar: `y` sobe quando algo público quebra, `z` quando não.

O pacote não vai ao PyPI enquanto não estiver maduro: o workflow `publish`
roda só à mão, e nenhuma tag o dispara. Quem usa a biblioteca a instala pelo
git, fixada num commit.

Uma tag `v*` publicada é imutável, e a `main` não recebe push forçado nem é
apagada: as regras do repositório no GitHub recusam os dois, sem exceção para
ninguém. Uma tag errada fica, e a próxima a corrige. Quem fixa um commit ou
uma tag pode confiar que o que fixou continua lá.
