# Mascaramento Lab — Guia de Criação da Infraestrutura

## Arquitetura do Lab

```
┌─────────────────┐       ┌──────────────┐       ┌─────────────────────┐
│  RDS PostgreSQL │──────▶│   AWS DMS    │──────▶│    Amazon S3        │
│  (Produção)     │       │  (Masking)   │       │    /raw/            │
└───────┬─────────┘       └──────────────┘       └─────────────────────┘
        │
        │  AWS Glue (JDBC Source)
        │  - Detecta PII
        │  - Mascara dados
        │
        ├──────────────────────────────────────▶┌─────────────────────┐
        │                                       │    Amazon S3        │
        │                                       │    /masked/         │
        │                                       └─────────────────────┘
        │
        └──────────────────────────────────────▶┌─────────────────────┐
                                                │  RDS PostgreSQL     │
                                                │  (Dev/QA)           │
                                                └─────────────────────┘

```

## O que a stack cria

| Recurso | Tipo | Detalhes |
|---------|------|----------|
| VPC | `10.0.0.0/16` | Com DNS habilitado |
| 2 Subnets públicas | `10.0.1.0/24` e `10.0.2.0/24` | Em AZs distintas |
| Internet Gateway | — | Attached na VPC |
| Route Table | — | Rota `0.0.0.0/0` → IGW |
| Security Group RDS | Porta 5432 | Aberto para `0.0.0.0/0` (lab) |
| Security Group DMS | Todo tráfego interno | CIDR `10.0.0.0/16` |
| RDS PostgreSQL 15.18 | `db.t3.micro` | Publicly accessible, SSL desabilitado |
| Parameter Group | `postgres15` | `rds.force_ssl=0` |
| S3 Bucket | `masking-lab-data-<ACCOUNT_ID>` | Block public access habilitado |
| VPC Endpoint S3 | Gateway | Permite DMS acessar S3 de dentro da VPC |
| IAM Role DMS→S3 | `masking-lab-dms-s3-role` | PutObject, GetObject, DeleteObject, ListBucket |
| IAM Role DMS VPC | `dms-vpc-role` | Criada condicionalmente (se não existir) |
| IAM Role DMS CW | `dms-cloudwatch-logs-role` | Criada condicionalmente (se não existir) |
| DMS Replication Instance | `dms.t3.medium` | 20 GB storage |
| DMS Source Endpoint | PostgreSQL | Aponta para RDS, database `masking_lab`, SSL off |
| DMS Target Endpoint | S3 (Parquet) | Bucket folder `raw/` |
| DMS Replication Task | Full Load | Com regras de mascaramento (CPF, email, cartão, telefone) |

---

## Regras de mascaramento aplicadas pelo DMS

| Coluna | Ação DMS | Resultado |
|--------|----------|-----------|
| `cpf` | `data-masking-digits-mask` (char `#`) | `###.###.###-##` |
| `email` | `data-masking-hash-mask` (SHA-256) | Hash de 64 caracteres |
| `numero_cartao` | `data-masking-digits-mask` (char `X`) | `XXXX-XXXX-XXXX-XXXX` |
| `telefone` | `data-masking-digits-randomize` | Dígitos substituídos por valores aleatórios |

---

## Como deployar

### Pré-requisitos

- AWS CLI configurado com credenciais que tenham permissão de admin
- Região: `us-east-1`

### 1. Criar a stack

```bash
aws cloudformation create-stack \
  --stack-name masking-lab \
  --template-body file://cfn-masking-lab.yaml \
  --parameters \
    ParameterKey=ExistsDMSVPCRole,ParameterValue=Y \
    ParameterKey=ExistsDMSCloudwatchRole,ParameterValue=Y \
    ParameterKey=DBMasterPassword,ParameterValue='Lab#Masking2024!' \
  --capabilities CAPABILITY_NAMED_IAM \
  --region us-east-1
```

> **Nota:** Se for a primeira vez usando DMS na conta, troque `Y` por `N` nos parâmetros das roles.

### 2. Acompanhar a criação (~12-15 min)

```bash
aws cloudformation wait stack-create-complete --stack-name masking-lab --region us-east-1
```

Ou acompanhe pelo console do CloudFormation.

### 3. Obter os outputs

```bash
aws cloudformation describe-stacks \
  --stack-name masking-lab \
  --query "Stacks[0].Outputs" \
  --output table \
  --region us-east-1
```

---

## Pós-deploy: Popular o banco de dados

> **⚠️ IMPORTANTE:** O Source Endpoint do DMS aponta para o database `masking_lab` (não o `postgres`).
> Você DEVE criar o database `masking_lab` primeiro, depois reconectar nele antes de criar o schema e a tabela.
> Se criar a tabela no database `postgres`, o DMS não vai encontrá-la.

### 4. Conectar no RDS

```bash
# Obter endpoint do RDS
RDS_HOST=$(aws cloudformation describe-stacks --stack-name masking-lab \
  --query "Stacks[0].Outputs[?OutputKey=='RDSEndpoint'].OutputValue" \
  --output text --region us-east-1)

echo "RDS Endpoint: $RDS_HOST"

# Conectar no banco postgres (banco default)
psql -h $RDS_HOST -U admin_lab -d postgres
```

### 5. Criar o database masking_lab

```sql
-- ⚡ Executar conectado no banco "postgres"
CREATE DATABASE masking_lab;
```

### 6. Reconectar no database masking_lab

```bash
# Desconectar do postgres (Ctrl+D ou \q) e reconectar no masking_lab
psql -h $RDS_HOST -U admin_lab -d masking_lab
```

Ou se já estiver no psql:
```sql
\c masking_lab
```

### 7. Criar schema, tabela e inserir dados iniciais

> **⚠️ Todos os comandos abaixo DEVEM ser executados conectado no database `masking_lab`.**
> Confirme no prompt do psql: deve mostrar `masking_lab=>` e não `postgres=>`.

```sql
-- Criar schema
CREATE SCHEMA lab_masking;

-- Criar tabela
CREATE TABLE lab_masking.clientes (
    id SERIAL PRIMARY KEY,
    nome_completo VARCHAR(200),
    cpf VARCHAR(14),
    email VARCHAR(150),
    telefone VARCHAR(20),
    data_nascimento DATE,
    numero_cartao VARCHAR(19),
    endereco TEXT,
    salario NUMERIC(12,2),
    observacao TEXT
);

-- Inserir dados fictícios (carga inicial - 5 registros)
INSERT INTO lab_masking.clientes (nome_completo, cpf, email, telefone, data_nascimento, numero_cartao, endereco, salario, observacao) VALUES
('Maria Silva Santos', '123.456.789-00', 'maria.silva@email.com', '(11) 98765-4321', '1985-03-15', '4532-1234-5678-9012', 'Rua das Flores, 123 - São Paulo/SP', 15000.00, 'Cliente premium desde 2019'),
('João Pedro Oliveira', '987.654.321-00', 'joao.oliveira@empresa.com', '(21) 91234-5678', '1990-07-22', '5412-9876-5432-1098', 'Av. Brasil, 456 - Rio de Janeiro/RJ', 8500.00, 'Sem restrições'),
('Ana Carolina Ferreira', '456.789.123-00', 'ana.ferreira@corp.com', '(31) 99876-5432', '1978-11-30', '4916-3456-7890-1234', 'Rua Minas Gerais, 789 - Belo Horizonte/MG', 22000.00, 'Diretora regional'),
('Carlos Eduardo Lima', '321.654.987-00', 'carlos.lima@tech.io', '(41) 98765-1234', '1995-01-10', '4532-6789-0123-4567', 'Av. Paraná, 321 - Curitiba/PR', 6200.00, 'Conta nova'),
('Fernanda Costa Souza', '654.321.987-00', 'fernanda.souza@mail.com', '(51) 91234-9876', '1982-09-05', '5412-2345-6789-0123', 'Rua Gaúcha, 654 - Porto Alegre/RS', 18500.00, 'VIP - atendimento prioritário');

-- Verificar que os dados estão no database correto
SELECT current_database(), count(*) FROM lab_masking.clientes;
-- Deve retornar: masking_lab | 5
```

---

## Iniciar a replicação com mascaramento

### 8. Criar pastas no S3

```bash
aws s3api put-object --bucket masking-lab-data-$(aws sts get-caller-identity --query Account --output text) --key raw/
aws s3api put-object --bucket masking-lab-data-$(aws sts get-caller-identity --query Account --output text) --key masked/
aws s3api put-object --bucket masking-lab-data-$(aws sts get-caller-identity --query Account --output text) --key glue-scripts/
```

### 9. Iniciar a DMS Task

```bash
# Obter ARN da task
TASK_ARN=$(aws cloudformation describe-stacks --stack-name masking-lab \
  --query "Stacks[0].Outputs[?OutputKey=='DMSTaskArn'].OutputValue" \
  --output text --region us-east-1)

# Iniciar
aws dms start-replication-task \
  --replication-task-arn $TASK_ARN \
  --start-replication-task-type start-replication \
  --region us-east-1
```

### 10. Acompanhar a task

```bash
aws dms describe-replication-tasks \
  --filters Name=replication-task-arn,Values=$TASK_ARN \
  --query "ReplicationTasks[0].{Status:Status,Progress:ReplicationTaskStats.FullLoadProgressPercent}" \
  --output table \
  --region us-east-1
```

Aguardar até `Status: stopped` (full-load concluído).

---

## Validar os dados mascarados

### 11. Listar arquivos no S3

```bash
BUCKET=$(aws cloudformation describe-stacks --stack-name masking-lab \
  --query "Stacks[0].Outputs[?OutputKey=='S3BucketName'].OutputValue" \
  --output text --region us-east-1)

aws s3 ls s3://$BUCKET/raw/ --recursive
```

### 12. Consultar dados migrados via S3 Select

```bash
aws s3api select-object-content \
  --bucket $BUCKET \
  --key "raw/lab_masking/clientes/LOAD00000001.parquet" \
  --expression "SELECT * FROM s3object LIMIT 5" \
  --expression-type SQL \
  --input-serialization '{"Parquet": {}}' \
  --output-serialization '{"CSV": {}}' \
  /dev/stdout
```

### 13. Consultar via Athena

```sql
-- Criar database no Athena
CREATE DATABASE IF NOT EXISTS masking_lab;

-- Criar tabela externa
CREATE EXTERNAL TABLE masking_lab.clientes_masked (
    id INT,
    nome_completo STRING,
    cpf STRING,
    email STRING,
    telefone STRING,
    data_nascimento INT,
    numero_cartao STRING,
    endereco STRING,
    salario DECIMAL(12,2),
    observacao STRING
)
STORED AS PARQUET
LOCATION 's3://masking-lab-data-<ACCOUNT_ID>/raw/lab_masking/clientes/';

-- Validar mascaramento
SELECT nome_completo, cpf, email, numero_cartao, telefone
FROM masking_lab.clientes_masked;
```

**Resultado esperado:**
- `cpf`: `###.###.###-##`
- `email`: hash SHA-256 de 64 caracteres
- `numero_cartao`: `XXXX-XXXX-XXXX-XXXX`
- `telefone`: dígitos aleatórios mantendo formatação

---

## Demonstração: Inserir novos dados e re-executar migração

Use este segundo insert para demonstrar ao cliente que o fluxo de mascaramento funciona de forma repetível com novos dados.

### 14. Inserir segunda carga de dados (10 registros adicionais)

```bash
# Conectar no database correto
psql -h $RDS_HOST -U admin_lab -d masking_lab
```

```sql
-- ⚠️ Confirme que está no database masking_lab (prompt: masking_lab=>)

INSERT INTO lab_masking.clientes (nome_completo, cpf, email, telefone, data_nascimento, numero_cartao, endereco, salario, observacao) VALUES
('Roberto Almeida Neto', '111.222.333-44', 'roberto.almeida@banco.com.br', '(11) 91111-2222', '1975-06-20', '4539-1111-2222-3333', 'Av. Paulista, 1000 - São Paulo/SP', 35000.00, 'Gerente de contas PJ'),
('Luciana Martins Rocha', '222.333.444-55', 'luciana.rocha@financeira.com', '(21) 92222-3333', '1988-12-01', '5221-4444-5555-6666', 'Rua Copacabana, 200 - Rio de Janeiro/RJ', 12000.00, 'Analista de crédito'),
('Pedro Henrique Barbosa', '333.444.555-66', 'pedro.barbosa@startup.io', '(48) 93333-4444', '1992-04-15', '4916-7777-8888-9999', 'Rua Florianópolis, 55 - Florianópolis/SC', 9800.00, 'Tech lead'),
('Camila Rodrigues Dias', '444.555.666-77', 'camila.dias@consultoria.com', '(61) 94444-5555', '1983-08-28', '4532-0000-1111-2222', 'SQN 310 Bloco A - Brasília/DF', 28000.00, 'Sócia diretora'),
('Thiago Nascimento Silva', '555.666.777-88', 'thiago.silva@industria.com.br', '(19) 95555-6666', '1990-02-10', '5412-3333-4444-5555', 'Rua Campinas, 789 - Campinas/SP', 7500.00, 'Supervisor de produção'),
('Juliana Pereira Costa', '666.777.888-99', 'juliana.costa@hospital.org', '(71) 96666-7777', '1979-10-05', '4539-6666-7777-8888', 'Av. Salvador, 321 - Salvador/BA', 19500.00, 'Coordenadora médica'),
('Marcos Vinícius Souza', '777.888.999-00', 'marcos.souza@logistica.com', '(85) 97777-8888', '1986-01-18', '5221-9999-0000-1111', 'Rua Fortaleza, 456 - Fortaleza/CE', 11000.00, 'Gerente de operações'),
('Beatriz Oliveira Lima', '888.999.000-11', 'beatriz.lima@educacao.edu.br', '(27) 98888-9999', '1994-07-30', '4916-2222-3333-4444', 'Av. Vitória, 100 - Vitória/ES', 6800.00, 'Professora universitária'),
('Rafael Gomes Ferreira', '999.000.111-22', 'rafael.ferreira@agro.com.br', '(62) 99999-0000', '1981-11-12', '4532-5555-6666-7777', 'Rod. Goiânia, km 15 - Goiânia/GO', 25000.00, 'Diretor comercial agro'),
('Patrícia Mendes Santos', '000.111.222-33', 'patricia.santos@varejo.com', '(92) 90000-1111', '1987-05-25', '5412-8888-9999-0000', 'Av. Manaus, 888 - Manaus/AM', 14000.00, 'Gerente regional norte');

-- Verificar total de registros
SELECT count(*) FROM lab_masking.clientes;
-- Deve retornar: 15
```

### 15. Re-executar a migração DMS

```bash
# Limpar dados antigos do S3 (opcional, para full-load limpo)
aws s3 rm s3://$BUCKET/raw/lab_masking/ --recursive

# Reiniciar a task (reload completo)
aws dms start-replication-task \
  --replication-task-arn $TASK_ARN \
  --start-replication-task-type reload-target \
  --region us-east-1
```

### 16. Validar nova migração

```bash
# Aguardar task finalizar, depois consultar
aws s3api select-object-content \
  --bucket $BUCKET \
  --key "raw/lab_masking/clientes/LOAD00000001.parquet" \
  --expression "SELECT * FROM s3object" \
  --expression-type SQL \
  --input-serialization '{"Parquet": {}}' \
  --output-serialization '{"CSV": {}}' \
  /dev/stdout
```

Agora os 15 registros devem aparecer com os campos mascarados, demonstrando que qualquer dado novo inserido na base de produção será automaticamente mascarado ao passar pelo DMS.

---

## Destruir a infraestrutura

```bash
# Esvaziar o bucket primeiro (obrigatório para delete)
aws s3 rm s3://masking-lab-data-$(aws sts get-caller-identity --query Account --output text)/ --recursive

# Deletar a stack
aws cloudformation delete-stack --stack-name masking-lab --region us-east-1

# Acompanhar
aws cloudformation wait stack-delete-complete --stack-name masking-lab --region us-east-1
```

---

## Troubleshooting

| Problema | Solução |
|----------|---------|
| `dms-vpc-role is not configured properly` | Deploy com `ExistsDMSVPCRole=N` |
| `no pg_hba.conf entry... no encryption` | O parameter group com `rds.force_ssl=0` já resolve. Se persistir, use `--ssl-mode require` no endpoint |
| `Invalid ReplicationInstance class` | Classe mínima do DMS é `dms.t3.medium` |
| `AccessDeniedFault` no target S3 | Verificar se a role `dms-s3-role` foi criada e tem acesso ao bucket |
| DMS Target S3 `Failed to connect` | Falta VPC Endpoint para S3. Criar Gateway Endpoint na route table da VPC |
| DMS Task `No tables were found` | A tabela foi criada no database errado. Deve estar em `masking_lab`, não em `postgres` |
| DMS Task falha com `Error in data masking` | Verificar se colunas são tipo STRING/VARCHAR (tipos numéricos não suportam `digits-mask`) |
| Athena `HIVE_BAD_DATA` em `data_nascimento` | Usar tipo `INT` (não STRING) — DMS grava DATE como INT32 (dias desde epoch) |

---

## Custo estimado

| Recurso | Custo/hora (aprox.) |
|---------|---------------------|
| RDS db.t3.micro | $0.018 |
| DMS dms.t3.medium | $0.078 |
| S3 | desprezível |
| **Total** | **~$0.10/hora** |

> Destrua a stack após os testes para evitar custos desnecessários.
