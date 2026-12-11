# Dashboards de créditos EC2

## Stop/start por créditos de I/O EBS

Importe [ec2-ebs-restarts.json](ec2-ebs-restarts.json) em **Dashboards → New
dashboard → Import JSON**. O painel lista os resultados reportados pelo
coletor nas últimas 24 horas por padrão, com horário de Brasília, nome,
UserID, ID da instância, conta, região e tipo. A tabela de resumo mostra
quantas operações e instâncias distintas aparecem por conta, região e resultado.

Use o filtro **Resultado** para ver `success` (voltou a `running`) ou
`failed` (falha encerrada). Nome e UserID podem ficar vazios quando as
tags correspondentes estão ausentes. O dashboard é preenchido à medida
que o coletor publica resultados em `aws.ec2.ebs_restart`.

Para notificar a lista de máquinas reiniciadas, use a
[regra de alerta](../alerts/README.md#stopstart-por-créditos-de-io-ebs).

## Créditos de I/O EBS

Importe `ec2-ebs-io-credits.json` como um novo dashboard. Consulta
`aws.ec2.ebs_io_balance` e apresenta tabela do último saldo, histórico por
instância e menor saldo observado por região. Todos os valores são percentuais
de 0 a 100. O histórico identifica as séries por nome, UserID, região e ID.

Os cinco filtros são os mesmos do dashboard de CPU: conta, região, ID da
instância, UserID e host.name. Selecione All para visualizar todos os alvos.
A janela inicial de 48 horas mostra o histórico recente. Para acompanhar vários
dias, selecione 7 dias. A atualização visual é horária e independente das
consultas na AWS. O histórico exibe as amostras de EBS, coletadas a cada
30 minutos por padrão.

O coletor atualizado precisa ter enviado pelo menos uma amostra de EBS.
Instâncias sem suporte ou sem dados não terão um valor artificial de zero.
A tabela pode mostrar uma amostra antiga dentro da janela selecionada.
O arquivo foi validado localmente quanto à sintaxe, filtros e referências;
a importação e execução devem ser confirmadas no SigNoz.

## Créditos de CPU

O filtro **Modo de créditos de CPU** permite selecionar `standard`, `unlimited`
ou **All** e se aplica aos três painéis. O atributo
`aws.ec2.cpu_credit_mode` também aparece como coluna na tabela e na legenda do
histórico por instância. O menor saldo regional continua agregado por conta e
região, respeitando o modo selecionado no filtro.

Atualize o coletor e a permissão IAM `ec2:DescribeInstanceCreditSpecifications`,
aguarde uma nova descoberta e coleta e importe novamente
`ec2-cpu-credits.json` no SigNoz. Amostras antigas não recebem o modo
retroativamente. Uma mudança de modo pode gerar duas linhas para a mesma
instância se ambos os modos estiverem presentes no período selecionado;
reduza o período para consultar o estado mais recente.

O filtro **Nome da instancia (host.name)** permite selecionar um ou mais nomes
da tag EC2 `Name`, ou **All**. Ele se aplica aos três painéis e usa o atributo
`host.name`, já enviado pelo coletor; não exige alteração nem reinício do serviço.

O filtro **UserID** usa o atributo `aws.ec2.tag.UserID`, extraído da tag EC2
`UserID` (respeitando maiúsculas e minúsculas). Ele se aplica aos três painéis
e também aparece como coluna na tabela. Atualize o coletor e envie uma nova
coleta antes de usar o dashboard atualizado. Amostras antigas não recebem
a tag retroativamente. Instâncias sem a tag continuam sendo coletadas, mas
não terão esse atributo para seleção no filtro. Alterações na tag são lidas
na próxima descoberta de instâncias.

Importe `ec2-cpu-credits.json` em **Dashboards → New dashboard → Import JSON → Upload JSON file** no SigNoz. O arquivo usa o formato atual V2 (`schemaVersion: v6`).

Selecione **All** nos filtros de conta, região, ID da instância, UserID, nome da instância e modo de créditos para exibir todos os alvos. A janela inicial é de 3 horas; para acompanhar a evolução, use 24 horas ou mais após manter o coletor em execução.

O dashboard contém:

- Tabela com a última amostra disponível por conta, região, ID, nome e tipo de instância. Ordene a coluna de valor para encontrar os menores saldos.
- Histórico por instância, com pontos visíveis para facilitar o teste com uma única coleta.
- Histórico do menor saldo observado por conta/região em cada intervalo de 5 minutos.

Todos os painéis consultam `aws.ec2.cpu_credit_balance`, em créditos, e aceitam os seis filtros. O limite por consulta é de 1.000 séries; filtre os alvos se ultrapassar esse volume. O nome da instância é opcional no coletor e pode aparecer vazio.

A coleta é horária. Atualizar o dashboard a cada 5 minutos não dispara uma coleta AWS. A tabela mostra a última amostra no período selecionado, que pode estar antiga; ausência de dados não significa zero. Não há limite de alerta pré-definido.

O JSON foi conferido localmente quanto à sintaxe e estrutura; a importação e as consultas precisam ser verificadas na sua instância SigNoz.

Referências oficiais:

- https://signoz.io/docs/dashboards/import-dashboard/
- https://signoz.io/docs/dashboards/dashboards-v2-api/
- https://signoz.io/docs/dashboards/using-variables-in-queries/
