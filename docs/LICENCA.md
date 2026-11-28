# Licença e módulos

O **núcleo MES** é sempre liberado: coleta, ordens de produção, OEE, paradas, tela
de TV, rastreabilidade básica, usuários e auditoria. Os demais módulos dependem de
uma licença assinada pela JKControl.

Escopo do produto: só o setor fabril. Financeiro, fiscal/NF-e, contabilidade e RH
ficam fora; o faturamento sai por um emissor de nota externo.

## Para o cliente (gestor)

1. **Admin → Licença e módulos** mostra o **código da instalação** (`JK-XXXX-XXXX-XXXX`).
2. Envie o código para a JKControl.
3. Recebeu o arquivo `.lic` (ou o texto `JKLIC1...`): escolha o arquivo ou cole o
   texto na mesma tela e clique em **Instalar licença**.

Não precisa de internet: o sistema só confere a assinatura.

| Situação | O que acontece |
|---|---|
| Válida | Módulos da licença funcionando |
| Venceu há até 30 dias (carência) | Tudo continua funcionando; faixa de aviso para o gestor |
| Venceu há mais de 30 dias | Módulos só para consulta |
| Sem licença ou inválida | Só o núcleo MES |

Em nenhum caso a coleta para ou algum dado é apagado. Passar do limite de
máquinas só gera um aviso.

Módulo liberado que a fábrica não usa pode ser escondido do menu em
**Configurações → Geral → Módulos** (não desliga nem apaga nada).

**Transição:** quem já usava a página Moldes pelo liga/desliga antigo continua com
ela por 30 dias depois da atualização, com aviso para instalar a licença.

## Para a JKControl (emitir licenças)

A chave privada fica em `C:\Users\JKControl\.jkcontrol\licenca_privada.pem`,
**fora do repositório**. Guarde uma cópia em local seguro: sem ela não dá para
emitir licenças novas, e trocar a chave invalida todas as licenças já emitidas.

```bash
# lista os módulos (pronto / em breve)
python_runtime\python.exe tools\licenca\gerar_licenca.py modulos

# emite (validade e máquinas são opcionais; sem elas, sem vencimento e sem limite)
python_runtime\python.exe tools\licenca\gerar_licenca.py emitir --instalacao JK-ABCD-EFGH-JKLM --cliente "Fábrica X" --modulos moldes --maquinas 45 --validade 2027-12-31

# confere uma licença
python_runtime\python.exe tools\licenca\gerar_licenca.py ver licenca_JK-ABCD-EFGH-JKLM.lic
```

- Modo integrado ao ERP do cliente: `--modulos cadastros_mestres:integrado,ficha_tecnica:integrado,estoque:integrado`
  (a tela avisa que o ERP é o dono dos dados; a API recebe cadastros e devolve os movimentos).
- Gestão fabril completa: `--modulos cadastros_mestres,ficha_tecnica,estoque,pedidos,pcp,mrp_compras,custos,expedicao`.
- `mrp_compras` exige `estoque` (usa os pedidos e o PCP se estiverem na licença); `custos` exige `ficha_tecnica`; `expedicao` exige `estoque` e `pedidos`.
- `pedidos` exige `cadastros_mestres`; `pcp` não depende de nenhum (usa as OPs, turnos e ciclos do MES).
- `mao_obra` (Produção por operador) não depende de nenhum: usa o cartão do operador que a máquina já publica.
- Módulo "em breve" pode ir na licença: liga sozinho quando sair numa atualização.
- Dependências são conferidas na emissão (ex.: `estoque` exige `ficha_tecnica`).

## Para quem desenvolve

```
app/modulos/
  catalogo.py    lista de módulos (id, grupo, dependências, menu, modos)
  assinatura.py  formato JKLIC1 + verificação Ed25519 (sem banco)
  licenca.py     código da instalação, licença instalada, carência
  registro.py    situação de cada módulo, menu, dependência FastAPI `exigir()`
tools/licenca/gerar_licenca.py   gerador (uso interno)
```

Módulo novo:

1. Acrescente em `CATALOGO` com `disponivel=True` e as entradas de `menu`.
2. Proteja as rotas no servidor: `dependencies=[Depends(_exigir_modulo("id"))]`
   para leitura e `_exigir_modulo("id", escrita=True)` para o que altera dados.
3. Tabelas do módulo entram nas migrações normais: são criadas sempre, mesmo sem
   licença. A licença só decide o que aparece e o que pode ser alterado.
