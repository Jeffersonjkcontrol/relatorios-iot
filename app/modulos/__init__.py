"""Módulos licenciados do produto.

- catalogo.py    lista de módulos (puro, sem banco)
- assinatura.py  formato e assinatura Ed25519 da licença (puro, sem banco)
- licenca.py     licença instalada, código da instalação, vencimento/carência
- registro.py    situação de cada módulo (ativo / leitura / desligado), menu, rotas

Importar este pacote não abre banco nenhum: o gerador de licenças (tools/licenca)
usa catalogo e assinatura direto.
"""
