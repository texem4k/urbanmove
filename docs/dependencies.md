# Dependencias añadidas

### Ir añadiendo dependencias a medida que crece el proyecto

| Dependencia | Ámbito | Motivo | Comando |
| :--- | :--- | :--- | :--- |
| `moto[s3,dynamodb,sns]` | Desarrollo (tests de `shared`) | Simula S3, DynamoDB y SNS dentro del proceso para probar los adaptadores AWS sin cuenta. Pendiente de acuerdo de los cuatro (plan §1.1). | pip install "moto[s3,dynamodb,sns]" boto3 pytest |
