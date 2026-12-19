using 'main.bicep'

param name = 'finops'
param authClientId = readEnvironmentVariable('FINOPS_AUTH_CLIENT_ID', '')
param authClientSecret = readEnvironmentVariable('FINOPS_AUTH_CLIENT_SECRET', '')
param grantSubscriptionReader = false
