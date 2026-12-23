<!-- brasilstack-brand:start -->
<p align="center">
  <img src="assets/branding/header.svg" alt="Reforma tributária | BrasilStack" width="100%">
</p>
<p align="center">
  <img src="assets/branding/badge-projeto.svg" alt="Projeto: BrasilStack">
  <img src="assets/branding/badge-idioma.svg" alt="Idioma: PT-BR">
  <img src="assets/branding/badge-area.svg" alt="Domínio: Fiscal e tributário">
  <img src="assets/branding/badge-tipo.svg" alt="Tipo: Produto">
  <img src="assets/branding/badge-open-source.svg" alt="Open source: Apache-2.0">
</p>
<!-- brasilstack-brand:end -->

# brasil-reforma-tributaria

Parte da [BrasilStack](https://github.com/BrasilStack): infraestrutura aberta para fazer negócios no Brasil.

API e SDK para empresas calcularem CBS, IBS e Imposto Seletivo (LC 214/2025),
construídos sobre a [calculadora oficial da Receita Federal](https://github.com/ReceitaFederal/calculadora-rtc-regime-regular).

```
ERP / sistema da empresa ──► Gateway (FastAPI, este projeto) ──► Calculadora oficial (Java, rede interna)
                              • chave de API por empresa           • regras e tabelas oficiais
                              • alíquotas de 2027 em diante         (CST, cClassTrib, NCM, NBS)
                              • histórico/auditoria                • memória de cálculo
```

O que o gateway acrescenta à calculadora oficial:

| | Calculadora oficial | Gateway |
|---|---|---|
| Autenticação | nenhuma | chave de API por empresa (hash SHA-256 em disco) |
| Alíquotas a partir de 2027 | precisam vir na requisição | preenchidas quando fixadas em norma; caso contrário, erro explícito |
| Histórico | não guarda | cada cálculo fica registrado, isolado por empresa |
| Cliente | REST | REST + SDK Python |

## Subir o ambiente

```bash
scripts/baixar-calculadora.sh          # calculadora oficial no commit fixado
podman compose up -d --build           # ou docker compose
podman compose exec -T gateway brasilstack-chaves nova "Empresa Exemplo Ltda"
```

A chave aparece uma única vez. A documentação interativa fica em `http://localhost:8000/docs`.

## Uso

O corpo segue o formato `OperacaoInput` da calculadora oficial. `id` e `versao` são opcionais.

```bash
curl -X POST http://localhost:8000/v1/calculos \
  -H "X-API-Key: $CHAVE" -H 'Content-Type: application/json' \
  -d '{
    "dhFatoGerador": "2027-03-10T10:00:00-03:00",
    "uf": "RS", "municipio": 4314902,
    "itens": [{"numero": 1, "nbs": "122011200", "cst": "200", "cClassTrib": "200028", "baseCalculo": 1200.00}]
  }'
```

Resposta: `id_calculo`, `aliquotas_estimadas`, `avisos`, `versoes` (gateway, calculadora, banco e tabela de
alíquotas usados) e `resultado` (resposta da calculadora oficial). O histórico guarda as mesmas versões.
Confira o `estadoItem` de cada item em `resultado.objetos`: `CALCULADO`, `CALCULO_SIMULADO`,
`INCONSISTENCIA_ENTRADA`, `NAO_IMPLEMENTADO` ou `FALHA_TECNICA`. Um item com erro não derruba os demais.

```python
from brasilstack.reforma_tributaria import MotorTributario

with MotorTributario(chave_api="mt_...", url="http://localhost:8000") as motor:
    resultado = motor.calcular(operacao)
    motor.dados_abertos("ncm", ncm="22030000", data="2027-01-01")
```

| Rota | Função |
|---|---|
| `POST /v1/calculos` | cálculo item a item |
| `GET /v1/calculos`, `GET /v1/calculos/{id}` | histórico da empresa |
| `POST /v1/base-calculo/nfe`, `/nfse` | base de cálculo unificada a partir dos campos da nota |
| `GET /v1/dados-abertos/...` | tabelas oficiais (cClassTrib, CST, NCM, NBS, fundamentação, alíquotas) |
| `GET /saude` | estado do gateway e versão da calculadora |

## Conferência em lote

**Experimental, sem revisão contábil.** Compara o IBS e a CBS informados nas notas com o recálculo. Usa a saída do
[`fiscal`](https://github.com/BrasilStack/fiscal), que lê os XMLs localmente:

```bash
brasilstack-fiscal --extrair notas/*.xml > notas.jsonl
export BRASILSTACK_CHAVE_API=mt_...
brasilstack-conferencia notas.jsonl --uf RS --municipio 4314902 --csv relatorio.csv --json relatorio.json
```

| Situação | Significado |
|---|---|
| `conferido` | Informado e recalculado coincidem, dentro da tolerância |
| `divergente` | Base, valor, alíquota ou redução não coincidem |
| `dado_insuficiente` | A nota não permite concluir ou o caso não é coberto; veja `motivo` |
| `falha_tecnica` | O cálculo não respondeu; rode de novo |

Todo item aparece no relatório, e uma nota ilegível ocupa uma linha. O JSON traz a localização de cada campo no XML,
o fundamento, as versões usadas e as causas possíveis. Uma causa só é apontada quando reproduz o valor informado.

Limites:

- A **classificação informada é aceita como está**. Se estiver errada, o item pode sair `conferido`.
- A **base** é comparada com a do serviço da calculadora oficial, que soma produto, frete, seguro e outras despesas e
  subtrai desconto, ICMS, FCP e ISS. Exige o contrato 1.2 do `fiscal`. Fica `nao_verificada`, com o motivo, em ICMS por
  substituição tributária, retido ou desonerado, importação, bem usado, item fora do total e locação de imóvel. Nesses
  casos, `conferido` vale só para o cálculo do tributo.
- O imposto é recalculado sobre a base informada, mesmo quando ela diverge.
- UF e município valem para o lote inteiro e são escolha sua. A nota traz mais de um município, e a regra de escolha
  ainda depende de revisão tributária.
- A data do fato gerador é presumida: previsão de entrega, depois saída, depois emissão (Decreto 12.955/2026, art. 11,
  §§ 8º a 10). O relatório mostra a data usada e sua origem. Se a entrega real foi em outro dia, vale a real. Exige o
  contrato 1.1 do `fiscal`; com o 1.0, só a emissão é conhecida. Na NFS-e, usa a emissão.
- Pagamento antecipado e serviço continuado têm regras próprias de data, que não são verificadas.
- Ficam como `dado_insuficiente`: Simples Nacional, devolução, ajuste, notas de crédito e débito, compra pública,
  diferimento, monofásico, crédito presumido, Imposto Seletivo, serviços financeiros e regimes opcionais de imóveis.
- A tolerância padrão é zero e se aplica só aos valores em reais.
- O CSV usa `;` e vírgula decimal. Os relatórios contêm dados fiscais: proteja os arquivos.

## Alíquotas

A partir de 2027, a calculadora oficial precisa receber as alíquotas. O gateway completa o que
faltar com `src/brasilstack/reforma_tributaria/dados/aliquotas.json` ou com o arquivo indicado em
`BRASILSTACK_ARQUIVO_ALIQUOTAS`. A tabela embutida só traz valores fixados em norma:

| Ano | CBS | IBS estadual | IBS municipal |
|---|---|---|---|
| 2027 | 10,4% | 0,05% | 0,05% |
| 2028 | não fixada | 0,05% | 0,05% |
| 2029 em diante | não fixada | não fixada | não fixada |

A CBS de 2027 parte da referência de 10,5% (Resolução do Senado nº 61/2026) e desconta 0,1 ponto
percentual (LC 214/2025, art. 347). Esse valor não vale para combustíveis dos arts. 172 a 180 nem
aplica o redutor de compras públicas. As fontes estão na própria tabela, e a **revisão tributária
humana ainda está pendente**.

Sem alíquota para o ano, a API responde 422; informe `aliquotasNominais` no item. Um arquivo próprio
pode marcar um ano com `"estimativa": true`: ele só é usado com `?aceitar_estimativas=true`
(ou `calcular(..., aceitar_estimativas=True)` no SDK), e a resposta traz `aliquotas_estimadas: true`.

A tabela aceita alíquota própria por UF (`ibsEstadual_por_uf`), por município
(`ibsMunicipal_por_municipio`, código IBGE) e de Imposto Seletivo por prefixo de NCM
(`seletivo_por_ncm`). Valores não inteiros são tratados como decimais exatos, sem `float`; no SDK,
voltam como `Decimal`.

## Configuração

| Variável | Padrão |
|---|---|
| `BRASILSTACK_CALCULADORA_URL` | `http://localhost:8080/api/calculadora` |
| `BRASILSTACK_ARQUIVO_CHAVES` | `dados-locais/chaves.json` |
| `BRASILSTACK_BANCO_AUDITORIA` | `dados-locais/auditoria.db` |
| `BRASILSTACK_ARQUIVO_ALIQUOTAS` | tabela embutida |
| `BRASILSTACK_TIMEOUT_SEGUNDOS` | `30` |

## Desenvolvimento

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[api,dev]"
.venv/bin/pytest
```

Sem configuração, os testes usam uma calculadora simulada. Para comparar com a calculadora oficial real:

```bash
scripts/baixar-calculadora.sh
podman build -f deploy/calculadora-oficial/Containerfile -t localhost/calculadora-rtc:local vendor/calculadora-rtc-regime-regular
podman run -d --rm --name calculadora-teste -p 127.0.0.1:18080:8080 localhost/calculadora-rtc:local
BRASILSTACK_TESTE_CALCULADORA_URL=http://127.0.0.1:18080/api/calculadora .venv/bin/pytest -m regressao
```

A CI roda as duas suítes em cada PR. **Não publique versão com a regressão oficial falhando.**

Para atualizar a calculadora: leia o `CHANGELOG.md` dela, troque o commit em
`deploy/calculadora-oficial/VERSAO`, ajuste as versões esperadas em `tests/test_regressao_oficial.py`
e rode a regressão. Se um valor mudar, confirme a causa na regra antes de alterar o esperado.

## Próximas etapas

1. Conferência em lote: cobrir os casos hoje insuficientes e criar interface.
2. Apuração (débitos × créditos × saldo a recolher) e simulação de split payment.
3. Comparativo da carga atual (PIS/Cofins/ICMS/ISS) com a nova, ano a ano até 2033.
4. Simples Nacional (calculadora oficial `calculadora-rtc-simples-nacional`).
5. Portal web.
6. Cotas por empresa.

## Licença

Código aberto sob a [Apache License 2.0](LICENSE). A licença não concede direito de uso das marcas BrasilStack; materiais de terceiros seguem as próprias licenças.
