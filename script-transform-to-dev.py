import sys
from awsglue.transforms import *
from awsglue.utils import getResolvedOptions
from pyspark.context import SparkContext
from awsglue.context import GlueContext
from awsglue.job import Job
from awsglue.dynamicframe import DynamicFrame
from pyspark.sql.functions import col, lit, concat, substring, sha2

args = getResolvedOptions(sys.argv, ['JOB_NAME'])
sc = SparkContext()
glueContext = GlueContext(sc)
spark = glueContext.spark_session
job = Job(glueContext)
job.init(args['JOB_NAME'], args)

# =============================================
# SOURCE: RDS PostgreSQL (Producao)
# =============================================
source_dyf = glueContext.create_dynamic_frame.from_options(
    connection_type="postgresql",
    connection_options={
        "useConnectionProperties": "true",
        "dbtable": "lab_masking.clientes",
        "connectionName": "masking-lab-rds-source",
    },
    transformation_ctx="source_dyf"
)

# =============================================
# TRANSFORM: Mascaramento parcial
# =============================================
df = source_dyf.toDF()

df_masked = df.select(
    col("id"),
    col("nome_completo"),
    concat(lit("***.***.***-"), substring(col("cpf"), 13, 2)).alias("cpf"),
    sha2(col("email"), 256).alias("email"),
    lit("******").alias("telefone"),
    col("data_nascimento"),
    concat(lit("****-****-****-"), substring(col("numero_cartao"), 16, 4)).alias("numero_cartao"),
    col("endereco"),
    col("salario"),
    col("observacao")
)

df_masked.cache()
df_masked.count()

# =============================================
# TARGET: Gravar no RDS Dev (DROP + CREATE via preactions)
# =============================================
masked_final = DynamicFrame.fromDF(df_masked, glueContext, "masked_final")

glueContext.write_dynamic_frame.from_options(
    frame=masked_final,
    connection_type="jdbc",
    connection_options={
        "useConnectionProperties": "true",
        "connectionName": "masking-lab-rds-dev",
        "dbtable": "lab_masking.clientes_masked",
        "preactions": "DROP TABLE IF EXISTS lab_masking.clientes_masked; CREATE TABLE lab_masking.clientes_masked (id INT, nome_completo VARCHAR(200), cpf VARCHAR(14), email VARCHAR(150), telefone VARCHAR(20), data_nascimento DATE, numero_cartao VARCHAR(19), endereco TEXT, salario NUMERIC(12,2), observacao TEXT);"
    },
    transformation_ctx="jdbc_target"
)

job.commit()
