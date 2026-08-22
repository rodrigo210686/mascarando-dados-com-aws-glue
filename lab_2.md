## Parte 2: Mascaramento com AWS Glue (PII Detection)

### 2.1 Criar IAM Role para o Glue

```bash
# Criar role
aws iam create-role \
  --role-name AWSGlueLabMaskingRole \
  --assume-role-policy-document '{
    "Version": "2012-10-17",
    "Statement": [{
      "Effect": "Allow",
      "Principal": {"Service": "glue.amazonaws.com"},
      "Action": "sts:AssumeRole"
    }]
  }'

# Attach policies
aws iam attach-role-policy \
  --role-name AWSGlueLabMaskingRole \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSGlueServiceRole

aws iam attach-role-policy \
  --role-name AWSGlueLabMaskingRole \
  --policy-arn arn:aws:iam::aws:policy/AmazonS3FullAccess
```

### 2.2 Preparar o RDS Dev

```bash
# Obter endpoint do RDS Dev (criado pelo CloudFormation)
RDS_DEV_HOST=$(aws cloudformation describe-stacks --stack-name masking-lab \
  --query "Stacks[0].Outputs[?OutputKey=='RDSDevEndpoint'].OutputValue" \
  --output text --region us-east-1)

echo "RDS Dev Endpoint: $RDS_DEV_HOST"

# Conectar e criar database + schema (tabela será criada automaticamente pelo Glue)
psql -h $RDS_DEV_HOST -U admin_lab -d postgres
```

```sql
CREATE DATABASE masking_lab;
\c masking_lab

CREATE SCHEMA lab_masking;
-- NÃO precisa criar tabela! O Glue job faz DROP+CREATE automaticamente via preactions.
```

## Parte 3: AWS Glue — Source JDBC direto do PostgreSQL

Diferente da Parte 1 (onde o Glue lia do S3), aqui o Glue conecta diretamente no RDS PostgreSQL, detecta PII e grava mascarado no S3 **e/ou** num segundo RDS.

### 3.1 Criar Glue Connection PRD (JDBC para o RDS Source)

```bash
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)

# Obter subnet e security group da stack
SUBNET_ID=$(aws cloudformation describe-stack-resources --stack-name masking-lab \
  --query "StackResources[?LogicalResourceId=='PublicSubnet1'].PhysicalResourceId" \
  --output text --region us-east-1)

SG_ID=$(aws cloudformation describe-stack-resources --stack-name masking-lab \
  --query "StackResources[?LogicalResourceId=='RDSSecurityGroup'].PhysicalResourceId" \
  --output text --region us-east-1)

RDS_HOST=$(aws cloudformation describe-stacks --stack-name masking-lab \
  --query "Stacks[0].Outputs[?OutputKey=='RDSEndpoint'].OutputValue" \
  --output text --region us-east-1)

# Criar arquivo JSON da connection (evita problemas de escape com ! no bash)
cat > /tmp/glue-connection-source.json << 'EOF'
{
  "Name": "masking-lab-rds-source",
  "ConnectionType": "JDBC",
  "ConnectionProperties": {
    "JDBC_CONNECTION_URL": "jdbc:postgresql://PLACEHOLDER_HOST:5432/masking_lab",
    "USERNAME": "admin_lab",
    "PASSWORD": "Lab#Masking2024!"
  },
  "PhysicalConnectionRequirements": {
    "SubnetId": "PLACEHOLDER_SUBNET",
    "SecurityGroupIdList": ["PLACEHOLDER_SG"],
    "AvailabilityZone": "us-east-1a"
  }
}
EOF

# Substituir placeholders
sed -i "s|PLACEHOLDER_HOST|$RDS_HOST|" /tmp/glue-connection-source.json
sed -i "s|PLACEHOLDER_SUBNET|$SUBNET_ID|" /tmp/glue-connection-source.json
sed -i "s|PLACEHOLDER_SG|$SG_ID|" /tmp/glue-connection-source.json

# Criar a connection
aws glue create-connection \
  --connection-input file:///tmp/glue-connection-source.json \
  --region us-east-1
```

### 3.2 Criar Glue Connection DEV (JDBC para o RDS Source)

```bash
RDS_DEV_HOST=$(aws rds describe-db-instances \
  --db-instance-identifier masking-lab-postgres-dev \
  --query "DBInstances[0].Endpoint.Address" \
  --output text --region us-east-1)

# Criar arquivo JSON da connection
cat > /tmp/glue-connection-dev.json << 'EOF'
{
  "Name": "masking-lab-rds-dev",
  "ConnectionType": "JDBC",
  "ConnectionProperties": {
    "JDBC_CONNECTION_URL": "jdbc:postgresql://PLACEHOLDER_HOST:5432/masking_lab",
    "USERNAME": "admin_lab",
    "PASSWORD": "Lab#Masking2024!"
  },
  "PhysicalConnectionRequirements": {
    "SubnetId": "PLACEHOLDER_SUBNET",
    "SecurityGroupIdList": ["PLACEHOLDER_SG"],
    "AvailabilityZone": "us-east-1a"
  }
}
EOF

# Substituir placeholders
sed -i "s|PLACEHOLDER_HOST|$RDS_DEV_HOST|" /tmp/glue-connection-dev.json
sed -i "s|PLACEHOLDER_SUBNET|$SUBNET_ID|" /tmp/glue-connection-dev.json
sed -i "s|PLACEHOLDER_SG|$SG_ID|" /tmp/glue-connection-dev.json

# Criar a connection
aws glue create-connection \
  --connection-input file:///tmp/glue-connection-dev.json \
  --region us-east-1

````


### 3.3 Criar Glue Job via Console (Visual ETL) — Passo a Passo

1. **AWS Glue Studio** → Visual ETL → Create Job
2. **Source:** JDBC → Connection: `masking-lab-rds-source`
   - Table: `lab_masking.clientes` (precisa incluir o schema no nome)
3. **Transform:** Adicionar nó **"Detect Sensitive Data"**
   - Scan: "Find sensitive data in each row"
   - Entities: `Person's name`, `Email Address`, `Credit Card`, `Phone Number`
   - **⚠️ IMPORTANTE:** Use APENAS UMA ação por coluna. Não misture ação global com fine-grained na mesma coluna.
   - Configurar **somente fine-grained actions** (sem ação global):
     - `cpf` → **Partial Redact** (manter últimos 4 dígitos)
     - `email` → **SHA-256 Hash**
     - `numero_cartao` → **Partial Redact** (manter últimos 4 dígitos)
     - `telefone` → **Redact** (substituir por `[MASKED]`)
     - `nome_completo` → **Redact** (substituir por `[MASKED]`)
   - **OU** se preferir simplicidade: usar apenas ação global **Redact** (sem fine-grained)
4. **Target 1:** Amazon S3 → `s3://masking-lab-data-<ACCOUNT_ID>/masked/` (Parquet)
5. **Target 2 (opcional):** JDBC → Connection para RDS Dev (ver seção C)

**Configuração do Job:**
- IAM Role: `AWSGlueLabMaskingRole` (ou a role da stack)
- Workers: **2** (mínimo, para não exceder limits do sandbox)
- Worker type: G.1X
- Glue version: 4.0

### B.3 Alternativa: Glue Job via Script (PySpark com JDBC Source)

```python
import sys
from awsglue.transforms import *
from awsglue.utils import getResolvedOptions
from pyspark.context import SparkContext
from awsglue.context import GlueContext
from awsglue.job import Job

args = getResolvedOptions(sys.argv, ['JOB_NAME'])

sc = SparkContext()
glueContext = GlueContext(sc)
spark = glueContext.spark_session
job = Job(glueContext)
job.init(args['JOB_NAME'], args)

# =============================================
# SOURCE: Ler direto do RDS PostgreSQL via JDBC
# =============================================
source_dyf = glueContext.create_dynamic_frame.from_catalog(
    database="masking_lab_catalog",
    table_name="lab_masking_clientes",
    connection_type="postgresql",
    connection_options={
        "useConnectionProperties": "true",
        "connectionName": "masking-lab-rds-source",
        "dbtable": "lab_masking.clientes"
    }
)

# Alternativa sem catalog (JDBC direto):
# source_dyf = glueContext.create_dynamic_frame.from_options(
#     connection_type="postgresql",
#     connection_options={
#         "useConnectionProperties": "true",
#         "connectionName": "masking-lab-rds-source",
#         "dbtable": "lab_masking.clientes"
#     }
# )

# =============================================
# TRANSFORM: Detectar e mascarar PII
# =============================================
from awsglue.transforms import *

masked_dyf = glueContext.create_dynamic_frame.from_options(
    frame=source_dyf,
    transformation_ctx="detect_pii",
    additional_options={
        "detect_pii": {
            "EntityTypesToDetect": ["PERSON_NAME", "EMAIL", "CREDIT_CARD", "PHONE_NUMBER"],
            "ActionToTake": "REDACT",
            "RedactText": "[MASKED]"
        }
    }
)

# =============================================
# TARGET 1: Gravar no S3 (zona masked)
# =============================================
glueContext.write_dynamic_frame.from_options(
    frame=masked_dyf,
    connection_type="s3",
    format="parquet",
    connection_options={
        "path": "s3://masking-lab-data-<ACCOUNT_ID>/masked/glue_jdbc/"
    }
)

# =============================================
# TARGET 2: Gravar no RDS Dev/QA (ver seção C)
# =============================================
# glueContext.write_dynamic_frame.from_options(
#     frame=masked_dyf,
#     connection_type="postgresql",
#     connection_options={
#         "useConnectionProperties": "true",
#         "connectionName": "masking-lab-rds-dev",
#         "dbtable": "lab_masking.clientes"
#     }
# )

job.commit()
```

### Consultar dados

```bash
RDS_DEV_HOST=$(aws cloudformation describe-stacks --stack-name masking-lab \
  --query "Stacks[0].Outputs[?OutputKey=='RDSDevEndpoint'].OutputValue" \
  --output text --region us-east-1)

echo "RDS Dev Endpoint: $RDS_DEV_HOST"

# Conectar 
psql -h $RDS_DEV_HOST -U admin_lab -d lab_masking

# Senha

Lab#Masking2024!
# query

SELECT * FROM lab_masking.clientes_masked;

```


### B.4 Agendar o Glue Job (Schedule)

```bash
# Criar trigger agendado (ex: todo dia às 2h da manhã)
aws glue create-trigger \
  --name masking-lab-schedule \
  --type SCHEDULE \
  --schedule "cron(0 2 * * ? *)" \
  --actions '[{"JobName": "masking-lab-glue-jdbc"}]' \
  --start-on-creation \
  --region us-east-1
```

> **Ponto para o cliente:** Com schedule, o Glue pode atualizar automaticamente a base de dev/QA todo dia com dados mascarados frescos da produção.

---

