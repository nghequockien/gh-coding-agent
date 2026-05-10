// infra/main.bicep
// Provisions: Azure Container Registry, Microsoft Foundry (AIServices),
//             Foundry Project, Key Vault, and RBAC role assignments.
// Deployed automatically by: azd up

targetScope = 'resourceGroup'

@description('Azure region. Hosted Agents currently require North Central US.')
@allowed(['northcentralus'])
param location string = 'northcentralus'

@minLength(1)
@maxLength(64)
@description('Environment name — used to generate unique resource names.')
param environmentName string

@description('GitHub OAuth App Client ID (stored in Key Vault)')
@secure()
param githubClientId string

@description('GitHub OAuth App Client Secret (stored in Key Vault)')
@secure()
param githubClientSecret string

@description('Session cookie signing secret (≥ 32 chars)')
@secure()
param sessionSecret string

var tags = { 'azd-env-name': environmentName }
var resourceToken = toLower(uniqueString(resourceGroup().id, environmentName, location))

// ─── Azure Container Registry ─────────────────────────────────────────────────
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acr${resourceToken}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false
    publicNetworkAccess: 'Enabled'
  }
}

// ─── Microsoft Foundry (AIServices account) ───────────────────────────────────
resource foundry 'Microsoft.CognitiveServices/accounts@2025-10-01-preview' = {
  name: 'foundry${resourceToken}'
  location: location
  tags: tags
  sku: { name: 'S0' }
  kind: 'AIServices'
  identity: { type: 'SystemAssigned' }
  properties: {
    allowProjectManagement: true
    customSubDomainName: 'foundry${resourceToken}'
  }
}

// ─── Foundry Project ──────────────────────────────────────────────────────────
resource foundryProject 'Microsoft.CognitiveServices/accounts/projects@2025-10-01-preview' = {
  parent: foundry
  name: 'agile-agent-project'
  location: location
  tags: tags
  identity: { type: 'SystemAssigned' }
  properties: {}
}

// ─── Model Deployment (gpt-4o) ────────────────────────────────────────────────
resource modelDeployment 'Microsoft.CognitiveServices/accounts/deployments@2025-10-01-preview' = {
  parent: foundry
  name: 'gpt-4o'
  sku: { name: 'GlobalStandard', capacity: 10 }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'gpt-4o'
      version: '2024-11-20'
    }
  }
}

// ─── Azure Key Vault ──────────────────────────────────────────────────────────
resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv${resourceToken}'
  location: location
  tags: tags
  properties: {
    sku: { family: 'A', name: 'standard' }
    tenantId: subscription().tenantId
    enableRbacAuthorization: true
    softDeleteRetentionInDays: 7
    enableSoftDelete: true
  }
}

resource secretClientId 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'github-client-id'
  properties: { value: githubClientId }
}

resource secretClientSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'github-client-secret'
  properties: { value: githubClientSecret }
}

resource secretSession 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'session-secret'
  properties: { value: sessionSecret }
}

// ─── RBAC: Foundry Project managed identity → ACR (pull images) ──────────────
var acrPullRoleId = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, foundryProject.id, acrPullRoleId)
  scope: acr
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPullRoleId)
    principalId: foundryProject.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

// ─── RBAC: Foundry Project managed identity → Key Vault (read secrets) ────────
var kvSecretsUserRoleId = '4633458b-17de-408a-b874-0445c86b69e6'
resource kvSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, foundryProject.id, kvSecretsUserRoleId)
  scope: keyVault
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', kvSecretsUserRoleId)
    principalId: foundryProject.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

// ─── RBAC: Foundry Project managed identity → Foundry (Azure AI User) ─────────
var aiUserRoleId = '53ca7b56-e21a-4f3a-870c-8e1b0b8f4dbf'
resource aiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(foundry.id, foundryProject.id, aiUserRoleId)
  scope: foundry
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', aiUserRoleId)
    principalId: foundryProject.identity.principalId
    principalType: 'ServicePrincipal'
  }
}

// ─── Outputs (consumed by azd and agent runtime) ─────────────────────────────
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = acr.properties.loginServer
output FOUNDRY_PROJECT_ENDPOINT string = '${foundry.properties.endpoint}api/projects/${foundryProject.name}'
output AZURE_AI_MODEL_DEPLOYMENT_NAME string = modelDeployment.name
output KEY_VAULT_NAME string = keyVault.name
