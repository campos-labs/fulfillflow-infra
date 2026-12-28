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
  à rede externa. O acesso HTTPS exige validação própria do proxy e do emissor.
- A entrega direta controla as réplicas fixas. Caso um escalonador assuma
  esse campo, retire-o da reaplicação direta para evitar disputa.
- A política Retain não protege dados contra a exclusão do nó Kind.
  Preserve os recursos até verificar persistência e recuperação.
