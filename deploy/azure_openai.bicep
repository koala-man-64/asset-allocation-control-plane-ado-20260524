targetScope = 'resourceGroup'

@description('Azure OpenAI account name.')
param accountName string = 'asset-allocation-openai'

@description('Azure region for the Azure OpenAI account.')
param location string = resourceGroup().location

@description('Object ID of the user-assigned managed identity used by the API runtime.')
param apiRuntimePrincipalId string

@description('Azure OpenAI deployment name. The application sends this value as AI_RELAY_MODEL.')
param deploymentName string = 'gpt-5.4-mini'

@description('Azure OpenAI model name.')
param modelName string = 'gpt-5.4-mini'

@description('Azure OpenAI model version.')
param modelVersion string = '2026-03-17'

@allowed([
  'GlobalStandard'
  'DataZoneStandard'
  'Standard'
])
@description('Azure OpenAI deployment SKU.')
param deploymentSkuName string = 'GlobalStandard'

@minValue(1)
@description('Initial Azure OpenAI deployment capacity.')
param deploymentCapacity int = 10

@description('Tags applied to Azure OpenAI resources.')
param tags object = {}

var cognitiveServicesOpenAiUserRoleDefinitionId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
)

resource account 'Microsoft.CognitiveServices/accounts@2026-03-01' = {
  name: accountName
  location: location
  kind: 'OpenAI'
  tags: tags
  sku: {
    name: 'S0'
  }
  properties: {
    customSubDomainName: accountName
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
    networkAcls: {
      bypass: 'None'
      defaultAction: 'Allow'
      ipRules: []
      virtualNetworkRules: []
    }
    restrictOutboundNetworkAccess: false
    storedCompletionsDisabled: true
  }
}

resource modelDeployment 'Microsoft.CognitiveServices/accounts/deployments@2026-03-01' = {
  parent: account
  name: deploymentName
  tags: tags
  sku: {
    name: deploymentSkuName
    capacity: deploymentCapacity
  }
  properties: {
    deploymentState: 'Running'
    model: {
      format: 'OpenAI'
      name: modelName
      version: modelVersion
    }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
}

resource apiRuntimeOpenAiUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(account.id, apiRuntimePrincipalId, cognitiveServicesOpenAiUserRoleDefinitionId)
  scope: account
  properties: {
    principalId: apiRuntimePrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: cognitiveServicesOpenAiUserRoleDefinitionId
  }
}

output accountName string = account.name
output endpoint string = account.properties.endpoint
output deploymentName string = modelDeployment.name
