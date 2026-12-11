# betmax-oracle

Tentativas automáticas de criar uma máquina Always Free da Oracle Cloud (região de Madrid), que costuma responder
"Out of host capacity".

- `tentar_oracle.py`: uma tentativa (apply de uma stack do Resource Manager, com o SDK `oci`).
- `.github/workflows/tentar-oracle.yml`: corre o script; só por `workflow_dispatch` (lançado de fora de 15 em 15 minutos).
- Registo de cada tentativa: ramo [`registo`](../../tree/registo), ficheiro `tentativas.log`.
- Pára sozinho quando a máquina existe, num erro que não é de capacidade, ou a partir de 24/12/2026.
- Se a Oracle responder 429 (demasiados pedidos), fica em pausa: 25 min (salta só uma execução), e o dobro a cada 429 seguido (50, 100, 200, até 4 h).

Nada sensível fica no repositório nem nos registos: as credenciais são segredos do Actions, o script tira OCIDs e
IPs de tudo o que escreve, e o IP da máquina só vai por Telegram para um chat privado.

Testes (sem chamadas à Oracle): `python -m pytest`
