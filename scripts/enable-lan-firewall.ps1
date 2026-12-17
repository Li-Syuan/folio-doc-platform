#Requires -RunAsAdministrator
param(
    [Parameter(Mandatory=$true)][System.Net.IPAddress]$ServerAddress,
    [Parameter(Mandatory=$true)][string]$InterfaceAlias
)
$ErrorActionPreference = 'Stop'
if (!(Get-NetIPAddress -IPAddress $ServerAddress.IPAddressToString -InterfaceAlias $InterfaceAlias -ErrorAction SilentlyContinue)) {
    throw '指定 IP 不屬於指定本機網卡，未修改防火牆。'
}
if (Get-NetFirewallRule -Name 'Folio-LAN-HTTPS' -ErrorAction SilentlyContinue) {
    throw '規則已存在，請先核對現有規則，不會自動放寬。'
}
New-NetFirewallRule -Name 'Folio-LAN-HTTPS' -DisplayName 'Folio LAN HTTPS (LocalSubnet only)' `
    -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8443,8444 `
    -LocalAddress $ServerAddress.IPAddressToString -RemoteAddress LocalSubnet `
    -InterfaceAlias $InterfaceAlias -Profile Private,Domain
