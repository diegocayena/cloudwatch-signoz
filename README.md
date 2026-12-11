# CloudWatch → SigNoz

## Correção de falhas AWS por conta/região

Falhas de descoberta e coleta são isoladas por alvo. O coletor preserva o
inventário anterior quando disponível e tenta a descoberta novamente no próximo
ciclo, mantendo os demais alvos funcionando. Roles em `role_arn` usam credenciais
renováveis; credenciais temporárias fixadas no ambiente exigem renovação externa.
Os clientes AWS usam timeouts e até três tentativas standard para erros
transitórios suportados pelo SDK.

Os logs de falha identificam conta, região, código AWS e request ID sem stack
traces duplicados. Para erros de horário, incluem a diferença aproximada para
a AWS quando a resposta contém Date. O trace do ciclo indica erro mesmo quando
as métricas dos outros alvos são enviadas.

Após atualizar o repositório no host Docker, execute
`bash scripts/update-collector.sh` para aplicar e verificar a correção somente
no container, sem alterar o relógio da VM. Consulte o
[procedimento de implantação e diagnóstico](docs/request-expired.md).

A aplicação também envia logs, traces e métricas operacionais ao SigNoz.
Consulte [instrumentação e validação](docs/telemetry.md).

## Publicação da imagem no GitHub

O workflow `.github/workflows/publish-image.yml` executa os testes e publica a
imagem no GitHub Container Registry (GHCR) quando uma tag é enviada ao GitHub.
O commit marcado deve conter o workflow. Não é necessário cadastrar secrets:
a autenticação usa o `GITHUB_TOKEN` automático, com `packages: write`.

Após commitar e enviar as alterações, publique uma versão:

```bash
git tag v0.2.0
git push origin v0.2.0
```

Acompanhe a execução na aba **Actions**. Ao terminar com sucesso, a imagem
estará em **Packages**, com o endereço:

```text
ghcr.io/diegoeneres/cloudwatch-signoz:v0.2.0
```

A imagem é construída para `linux/amd64`. Cada tag Git gera uma tag de imagem
(caracteres incompatíveis com tags Docker são normalizados pela metadata-action).
Não é criada uma tag `latest`; utilize a versão desejada explicitamente.

Para baixar na VM:

```bash
docker pull ghcr.io/diegoeneres/cloudwatch-signoz:v0.2.0
```

Se o pacote for privado, autentique primeiro com `docker login ghcr.io`, usando
seu usuário GitHub e um token com `read:packages` como senha. Para usar a imagem
no Compose, substitua `build: .` por
`image: ghcr.io/diegoeneres/cloudwatch-signoz:v0.2.0` e execute
`docker compose up -d`. Preserve as configurações de ambiente e volume.

Referência: https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images

Serviço Python que implementa o coletor descrito na proposta executiva: descobre instâncias EC2
T-family em múltiplas contas/regiões, consulta `AWS/EC2/CPUCreditBalance` a cada hora e
envia a métrica ao SigNoz Cloud via OTLP/HTTP JSON.

## Executar

1. Copie os exemplos: `cp config.example.yaml config.yaml` e `cp .env.example .env`.
2. No `.env`, informe `AWS_ACCOUNT_ID`, `AWS_REGIONS`, `AWS_ACCESS_KEY_ID`,
   `AWS_SECRET_ACCESS_KEY` e `SIGNOZ_INGESTION_KEY`. Use `AWS_SESSION_TOKEN` apenas para
   credenciais temporárias.
3. Em `config.yaml`, substitua `<REGION>` no endpoint do SigNoz pela região do seu ambiente
   SigNoz Cloud (ela pode ser diferente da região AWS).
4. Execute `docker compose up -d --build`.

O Docker Compose injeta as credenciais no container e o `boto3` as carrega automaticamente. Os
arquivos `.env` e `config.yaml` estão no `.gitignore` para evitar o versionamento de segredos.

Defina todas as regiões AWS em uma lista separada por vírgulas, sem espaços:

```env
AWS_REGIONS=sa-east-1,us-east-1,us-east-2,us-west-2,eu-west-1
```

O serviço cria um coletor lógico para cada região, consulta todas em paralelo e identifica cada
amostra com o atributo `cloud.region`. Alterar o `.env` e reiniciar o container adiciona ou remove
regiões da coleta.

Para validar uma única coleta localmente:

```bash
python -m venv .venv
.venv/bin/pip install -e '.[test]'
SIGNOZ_INGESTION_KEY=... .venv/bin/cloudwatch-signoz --config config.yaml --once
```

## Stop/start por créditos de I/O do EBS

Ative `ebs_restart.enabled: true` no `config.yaml` em uso. O coletor inicia a
checagem diariamente no minuto das **06:10 BRT (UTC−03:00)**. A rotina seleciona
instâncias em execução dos tipos `t3.micro` e `t3a.micro` com a amostra mais
recente de `EBSIOBalance%` entre 0% e 20%, inclusive, obtida nos últimos
15 minutos. Novos comandos de stop só podem sair até 06:15 BRT. Se o coletor
estiver desligado no minuto agendado, a seleção daquele dia é pulada.

Aplique o bloco `AllowStopStartMicroInstances` de `iam-policy.json` à
identidade que o coletor usa em cada conta. Para alvos com `role_arn`, aplique
esse bloco à role assumida. A condição IAM restringe os dois tipos de
instância diretamente.

A rotina aguarda `stopped` antes de enviar o start e registra sucesso quando
a instância retorna a `running`. O SQLite no volume `restart-state` guarda
o progresso e permite retomar operações pendentes após reiniciar o coletor.
Mantenha esse volume e use uma única réplica da rotina por conta/região.

No SigNoz, use `aws.ec2.ebs_restart` e filtre `restart.result = success`
para listar os reinícios concluídos por `aws.ec2.tag.UserID`, `host.id` e
`host.name`. O nome vem da tag `Name` da instância, quando disponível.
O valor `failed` identifica falhas encerradas. Erros durante tentativas de
start aparecem nos logs, e a rotina continua tentando enquanto a instância
estiver parada.

## AWS IAM

O inventário consulta `DescribeInstanceCreditSpecifications` na EC2 e inclui
`aws.ec2.cpu_credit_mode` (`standard` ou `unlimited`) nas métricas enviadas ao
SigNoz, permitindo filtrar e agrupar por modo de créditos. A consulta ocorre
no intervalo de descoberta (`discovery_interval_seconds`), em lotes de até
1000 instâncias, sem adicionar consultas de métricas ao CloudWatch.
Atualize a policy do usuário ou da role de destino com
`ec2:DescribeInstanceCreditSpecifications`, conforme `iam-policy.json`.
Respostas sem modo conhecido omitem o atributo, sem presumir Standard.
Se a consulta falhar, aplica-se o tratamento de falhas de descoberta descrito
acima: preservação do inventário anterior e nova tentativa no próximo ciclo.

Referência: [API da EC2](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_DescribeInstanceCreditSpecifications.html).

Anexe `iam-policy.json` ao usuário IAM dono da Access Key. Para consultar outra conta, a
credencial-base também precisa de `sts:AssumeRole`, e a role de destino deve confiar nesse usuário.
`external_id` é aceito por alvo quando exigido pela trust policy. Em produção, prefira uma IAM
Role associada à VM em vez de credenciais permanentes sempre que isso for possível.

## Métrica e dashboard

O coletor também consulta `AWS/EC2/EBSIOBalance%` e envia ao SigNoz como
`aws.ec2.ebs_io_balance`, gauge em percentual de 0 a 100, com os mesmos atributos
de conta, região, instância, `host.name` e `aws.ec2.tag.UserID`.
A consulta usa `Average` e período de 300 segundos. EBS é consultado na primeira
execução e depois a cada 30 minutos por conta/região (`ebs_interval_seconds: 1800`).
CPU é consultada a cada hora por padrão (`interval_seconds: 3600`).
Os intervalos são independentes. Quando as duas coletas coincidem, o coletor
agrupa as consultas.
O relógio fica em memória; reiniciar o serviço ou executar `--once` coleta EBS
novamente. Em caso de falha, o coletor tenta novamente no próximo horário
previsto para a métrica.
Uma consulta sem dados também conta como executada. Cada coleta envia o saldo
mais recente da janela de consulta.
Essa métrica representa créditos de I/O EBS da instância e só está disponível
nos tipos compatíveis. Ausência de dados não é convertida em zero.
O escopo de descoberta continua sendo EC2 T-family; instâncias de outras
famílias não são incluídas por esta alteração. Não são necessárias permissões
IAM adicionais. O dashboard e o alerta existentes continuam dedicados a CPU.

São até 250 instâncias por lote quando as duas métricas estão previstas e 500
quando somente CPU está prevista, respeitando o limite de 500 consultas por
chamada. `samples_sent` passa a contar as amostras
das duas métricas, e não a quantidade de instâncias.

Disponibilidade: https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/viewing_metrics_with_cloudwatch.html

- Nome: `aws.ec2.cpu_credit_balance`
- Unidade: crédito
- Atributos: `cloud.account.id`, `cloud.region`, `host.id`, `host.name` e
  `aws.ec2.instance.type`

Esses atributos permitem os filtros solicitados na proposta. No SigNoz, crie um dashboard com a
métrica acima e um alerta conforme o limite operacional escolhido. Um limite universal não foi
fixado: o impacto de saldo baixo depende do tipo e do modo de créditos (Standard/Unlimited).

O serviço redescobre instâncias a cada hora e agrupa até 500 métricas por chamada do
CloudWatch e consulta regiões em paralelo. Além dos saldos de créditos, não coleta utilização de CPU, memória ou disco. A janela de consulta
é de duas horas para tolerar atrasos de publicação; somente a amostra mais recente é enviada.
