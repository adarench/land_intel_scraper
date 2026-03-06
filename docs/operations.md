# Operations

Local run:

```bash
zoning db init
zoning crawl discover-jurisdictions
zoning crawl jurisdiction --slug lehi
zoning parse jurisdiction --slug lehi
zoning extract jurisdiction --slug lehi
zoning export statewide-source-registry
zoning export extraction-coverage
```

Azure deployment bias:

- run CLI tasks in Azure Container Apps jobs or long-running workers
- point storage backend to Azure Blob
- point database URL to Azure Database for PostgreSQL Flexible Server
