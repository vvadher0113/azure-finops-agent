// FinOps Agent portal on Azure Container Apps.
// Read-only by design: the app's managed identity only ever gets reader roles.

targetScope = 'resourceGroup'

@description('Short name used to build resource names.')
@minLength(3)
@maxLength(16)
param name string = 'finops'

param location string = resourceGroup().location

@description('Container image to run.')
param image string = 'ghcr.io/vvadher0113/azure-finops-agent:latest'

@description('Client ID of the Entra app registration used for sign-in. Leave empty only for a private test.')
param authClientId string = ''

@description('Client secret of that app registration.')
@secure()
param authClientSecret string = ''

@description('Give the identity Reader and Cost Management Reader on this subscription so it can pull costs and inventory.')
param grantSubscriptionReader bool = false

param tags object = {
  app: 'finops-agent'
  env: 'prod'
}

var suffix = uniqueString(resourceGroup().id, name)
var authEnabled = !empty(authClientId)

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${name}-${suffix}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${name}-${suffix}'
  location: location
  tags: tags
}

resource env 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${name}-${suffix}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${name}-${take(suffix, 6)}'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: env.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8501
        transport: 'auto'
        allowInsecure: false
      }
      secrets: authEnabled ? [
        { name: 'microsoft-provider-authentication-secret', value: authClientSecret }
      ] : []
    }
    template: {
      containers: [
        {
          name: 'portal'
          image: image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: [
            { name: 'FINOPS_DATA', value: '/app/data/demo' }
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
          ]
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: '/_stcore/health', port: 8501 }
              initialDelaySeconds: 20
              periodSeconds: 30
            }
          ]
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

// Entra ID sign-in (Easy Auth). Anyone without a session is sent to sign in.
resource auth 'Microsoft.App/containerApps/authConfigs@2024-03-01' = if (authEnabled) {
  parent: app
  name: 'current'
  properties: {
    platform: { enabled: true }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: authClientId
          clientSecretSettingName: 'microsoft-provider-authentication-secret'
          openIdIssuer: '${environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
        }
        validation: {
          allowedAudiences: [ 'api://${authClientId}' ]
        }
      }
    }
  }
}

module readers 'modules/subscription-readers.bicep' = if (grantSubscriptionReader) {
  name: 'finops-readers'
  scope: subscription()
  params: {
    principalId: identity.properties.principalId
  }
}

output url string = 'https://${app.properties.configuration.ingress.fqdn}'
output identityPrincipalId string = identity.properties.principalId
output identityClientId string = identity.properties.clientId
