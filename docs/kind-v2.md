# Central autenticada no Kind

O perfil `kind-v2` usa a aplicação [9025c43](https://github.com/campos-labs/fulfillflow/commit/9025c43622721de6456d37f82158eac1a0ada6b3).
A referência local `fulfillflow-v2-runtime:source-9025c4362272` identifica a origem do build.
Para verificar a execução, compare o identificador da imagem carregada no nó
com o das seis cargas e dos três jobs. A etiqueta sozinha não comprova essa identidade.

## Conferência sem cluster

Na raiz do repositório, com Python 3.12, uv e PowerShell disponíveis, execute:

```powershell
uv sync --frozen
uv run --frozen python scripts/setup_validation_tools.py
uv run --frozen python -m unittest discover -s tests -p 'test_kind*.py'
.\.tools\kubectl\kubectl.exe kustomize k8s/overlays/kind-v2
```

A preparação das ferramentas pode baixar binários. A renderização dispensa
Docker, credenciais e acesso ao Azure. A saída conjunta serve para inspeção.

## Limites de implantação

- Use o cluster de um nó `fulfillflow-v2-04` de `config/kind-v2.yaml`, o namespace
  `fulfillflow-v2` e a classe `fulfillflow-v2-retain`. Não aponte para um contexto 1.x.
- Carregue a imagem local no nó antes das migrações. A política `Never` impede
  a substituição por uma imagem de registro. Prepare as dependências, aguarde
  os três jobs e só então inicie o runtime. Não aplique o conjunto de uma vez.
- Além dos segredos dos serviços, forneça `identity-db` (chave `password`) e
  `identity-realm` (chave `realm.json`). Prepare o realm com o script
  `scripts/prepare_identity.py` da aplicação. Mantenha senhas e arquivos gerados
  fora do Git e das evidências.
- O perfil local usa HTTP restrito ao loopback do host, com Keycloak em
  `http://localhost:18880`, retorno em `http://localhost:19800/auth/callback`
  e acesso interno do Core a `http://keycloak:8080`. Não exponha esse perfil
  à rede externa. O ensaio HTTPS usa o perfil temporário descrito abaixo.
- A entrega direta controla as réplicas fixas. Caso um escalonador assuma
  esse campo, retire-o da reaplicação direta para evitar disputa.
- A política Retain não protege dados contra a exclusão do nó Kind.
  Preserve os recursos até verificar persistência e recuperação.

## Jornada local em PowerShell 7.4+

Use um checkout limpo da aplicação em `../fulfillflow` na revisão indicada,
com o ambiente de desenvolvimento sincronizado e o Chromium do Playwright
instalado. Execute a conferência anterior. Use o Kind v0.30.0 no PATH,
Docker Desktop em Linux e portas 19800 e 18880 livres. Use uma sessão
dedicada do PowerShell. Não prossiga após erro.

```powershell
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$app = (Resolve-Path ../fulfillflow).Path
if ((git -C $app rev-parse HEAD) -ne '9025c43622721de6456d37f82158eac1a0ada6b3' -or (git -C $app status --porcelain)) { throw 'Confira o checkout da aplicação' }
$ap = "$app/.venv/Scripts/python.exe"
$k = (Resolve-Path .tools/kubectl/kubectl.exe).Path
$n = 'fulfillflow-v2'
$private = "$env:LOCALAPPDATA/FulfillFlow/kind-v2-04"
$env:KUBECONFIG = "$private/kubeconfig"
$image = 'fulfillflow-v2-runtime:source-9025c4362272'
& $ap "$app/scripts/prepare_identity.py" --output $private
docker build --target runtime -t $image $app
kind create cluster --config config/kind-v2.yaml --kubeconfig $env:KUBECONFIG --wait 120s
if ((& $k config current-context) -ne 'kind-fulfillflow-v2-04') { throw 'Contexto incorreto' }
kind load docker-image --name fulfillflow-v2-04 $image
& $k create namespace $n
uv run --frozen python -m scripts.kind_v2 --identity $private --kubectl $k
& $k apply -k k8s/overlays/kind-v2/foundations
foreach ($name in 'postgres','identity-db','rabbitmq') {
    & $k -n $n rollout status "statefulset/$name" --timeout=300s
}
& $k -n $n rollout status deploy/keycloak --timeout=300s
& $k create -k k8s/overlays/kind-v2/migrations
& $k -n $n wait --for=condition=complete jobs --all --timeout=180s
& $k apply -k k8s/overlays/kind-v2/runtime
& $k -n $n rollout status deployment --timeout=180s
uv run --frozen python -m scripts.kind_v2 --verify-image --kubectl $k
$realm=Get-Content "$private/realm.json" -Raw | ConvertFrom-Json
foreach($role in 'operator','viewer'){
$subject=($realm.users | Where-Object username -eq $role).id
& $k -n $n exec deploy/core -- python -m fulfillflow.access.operations --issuer http://localhost:18880/realms/fulfillflow --subject $subject --name "Synthetic $role" --role $role --enable --executor "$env:USERNAME" --reason 'Preparação sintética explícita'
if($LASTEXITCODE){throw 'access'}
}
```

A preparação preserva segredos existentes e recusa um conjunto incompleto.
Guarde a pasta privada fora do repositório. Não regenere credenciais sobre
volumes antigos. O verificador compara o índice Docker com o do nó e o ID
local da imagem com o dos pods. Ele exige as seis réplicas prontas e três
jobs concluídos antes da coleta dos pods de migração.

Em dois terminais separados, mantenha os túneis abertos, um comando por terminal.

```powershell
.\.tools\kubectl\kubectl.exe --kubeconfig "$env:LOCALAPPDATA/FulfillFlow/kind-v2-04/kubeconfig" -n fulfillflow-v2 port-forward --address 127.0.0.1 svc/core 19800:8000
.\.tools\kubectl\kubectl.exe --kubeconfig "$env:LOCALAPPDATA/FulfillFlow/kind-v2-04/kubeconfig" -n fulfillflow-v2 port-forward --address 127.0.0.1 svc/keycloak 18880:8080
```

No terminal inicial, use uma remessa Alpha nova. O verificador escreve
uma ocorrência com chaves estáveis e confere a recusa de escrita do leitor.

```powershell
$url='http://localhost:19800'
$env:FULFILLFLOW_SESSION_FILE="$private/operator.json"
foreach($role in 'operator','viewer'){
& $ap "$app/scripts/login_operator.py" --base-url $url --username $role --credentials-file "$private/credentials.json" --output "$private/$role.json"
if($LASTEXITCODE){throw "login $role"}
}
$demo = & $ap "$app/scripts/prepare_demo_v13.py" --base-url $url | ConvertFrom-Json
$id = ($demo.shipments | Where-Object tracking_code -eq V13ALPHA0001).id
& $ap scripts/verify_kind_v2.py --sessions $private --shipment $id
```

Envie o cenário uma única vez. Se houver incerteza no envio, consulte o
evento aceito conforme o README da aplicação antes de outra operação.

```powershell
$env:FULFILLFLOW_SESSION_FILE="$private/operator.json"
$value=& $k -n $n get secret tracking-runtime -o jsonpath='{.data.CARRIER_ALPHA_WEBHOOK_SECRET}'
if (!$LASTEXITCODE -and $value){
$env:CARRIER_ALPHA_WEBHOOK_SECRET=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($value))
try { & $ap "$app/scripts/simulate_carrier_events.py" --base-url http://localhost:19800 --carrier carrier-alpha --tracking-code V13ALPHA0001 --scenario valid } finally {Remove-Item Env:CARRIER_ALPHA_WEBHOOK_SECRET; $value=$null}
}
& $ap scripts/verify_kind_v2.py --sessions $private --shipment $id --read-only
```

A simulação e as notificações são assíncronas. Repita apenas a consulta
`--read-only` até confirmar quatro eventos aplicados e quatro notificações
simuladas com os mesmos identificadores. A segunda remessa permanece pendente.

## Recuperação e encerramento

Para reproduzir a falha somente no cluster descartável, registre primeiro o
sucesso do verificador. Altere temporariamente a sonda de Tracking e confira
a falta de uma réplica pronta. Com uma réplica e `maxUnavailable: 1`, a condição
`Available` isolada pode permanecer verdadeira. Aplique a configuração conhecida
somente com schema compatível, sem repetir o cenário nem executar downgrade.

```powershell
if ((& $k config current-context) -ne 'kind-fulfillflow-v2-04') { throw 'Contexto incorreto' }
try {
    & $k -n $n patch deployment tracking --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe/httpGet/path","value":"/health/invalid-kind4"}]'
    & $k -n $n get pods -l app.kubernetes.io/name=tracking
    Read-Host 'Confira a timeline indisponível e o histórico acessível. Enter para restaurar'
} finally {
    & $k apply -k k8s/overlays/kind-v2/runtime
    & $k -n $n rollout status deploy/tracking --timeout=180s
}
uv run --frozen python -m scripts.kind_v2 --verify-image --kubectl $k
& $ap scripts/verify_kind_v2.py --sessions $private --shipment $id --read-only
```

Encerre os dois túneis com Ctrl+C. Para pausar sem remover o nó, use
`docker stop fulfillflow-v2-04-control-plane`. Retome com `docker start fulfillflow-v2-04-control-plane`, confira a prontidão, reabra os túneis e
refaça o login. A exclusão do cluster elimina o armazenamento local do nó.

## HTTPS e persistência no mesmo cluster

Depois da entrega Alpha e da recuperação de Tracking, encerre ambos os
túneis HTTP. Use o mesmo terminal inicial com `$ap`, `$private`, `$k`, `$n`,
`$env:KUBECONFIG` e `$id`. Reserve as portas 19443 e 18443. Execute somente
no cluster sintético. O perfil troca a configuração dos dois deployments
e habilita explicitamente os dois usuários de teste no Core.

O emissor é `https://127.0.0.1:18443/realms/fulfillflow-tls`. Esse realm tem
seus próprios sujeitos e aceita somente `https://localhost:19443/auth/callback`.
O vínculo por emissor e sujeito mantém as identidades HTTP separadas.
O Core usa o serviço interno `http://keycloak:8080/realms/fulfillflow-tls`
para descoberta e troca de código. O emissor validado continua sendo o público.

```powershell
$tls = @('--identity', $private, '--kubectl', $k)
& $ap scripts/kind_tls.py @tls
& $ap scripts/verify_kind_tls.py @tls --shipment $id write
& $k -n $n rollout restart deployment/core deployment/keycloak
& $k -n $n rollout status deploy/core --timeout=180s
& $k -n $n rollout status deploy/keycloak --timeout=240s
uv run --frozen python -m scripts.kind_v2 --verify-image --kubectl $k
& $ap scripts/verify_kind_tls.py @tls --shipment $id resume
& $ap scripts/verify_kind_tls.py @tls --shipment $id login
```

- `write` usa HTTPX com o formulário real do Keycloak. Verifica o callback e
  os atributos Secure e HttpOnly dos cookies de login e sessão. Exercita
  logout sem CSRF, escrita proibida ao leitor e atendimento idempotente pelo
  operador em uma segunda ocorrência, com chaves próprias.
- `resume` reutiliza as sessões ainda válidas sem login. Execute dentro do
  prazo da sessão. Confira quatro ações, quatro notificações correlacionadas
  e recusa das duas sessões após logout. Se expirar, repita a sequência a
  partir de `write`, sem reenviar eventos.
- `login` autentica novamente, consulta o atendimento existente e encerra
  as sessões. Confira o mesmo ID de ocorrência nas três etapas.

Cada execução cria dois proxies de teste em loopback, com túneis temporários
para o Core e o Keycloak. O certificado efêmero é confiado apenas pelo cliente
do teste, com validação de nome e sem instalação no sistema. Os proxies
descartam os cabeçalhos de encaminhamento do cliente e definem os próprios.
Os destinos confiam no encaminhamento via loopback. Não use esses proxies em
rede pública. A validação em Chromium pertence ao perfil HTTP. O ensaio HTTPS
cobre o protocolo e as APIs, sem simular a confiança de um navegador ou um
ingresso do AKS.

### Restaurar o perfil HTTP

Retire os parâmetros temporários de proxy e reaplique as fases abaixo,
inclusive se o ensaio tiver sido interrompido. Preserve os bancos e o realm TLS.

```powershell
if ((& $k config current-context) -ne 'kind-fulfillflow-v2-04') { throw 'Contexto incorreto' }
& $k -n $n set env deploy/keycloak KC_PROXY_HEADERS- KC_PROXY_TRUSTED_ADDRESSES-
& $k -n $n set env deploy/core FORWARDED_ALLOW_IPS-
& $k apply -k k8s/overlays/kind-v2/foundations
& $k apply -k k8s/overlays/kind-v2/runtime
& $k -n $n rollout status deployment --timeout=300s
```

Reabra os túneis HTTP, autentique novamente com `login_operator.py` para
cada papel e execute `verify_kind_v2.py` com `--read-only`. Confira a ocorrência
original. Após reiniciar o nó, aguarde a prontidão dos serviços e verifique
as imagens antes de retomar. O DNS e os bancos podem iniciar após as APIs.
