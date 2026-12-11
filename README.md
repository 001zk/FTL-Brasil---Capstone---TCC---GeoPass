<p align="center">
<img src="FTL%20Brasil%20Logo.png" alt="Future Tech Leaders" width="560">
</p>

<h1 align="center">GeoPass</h1>

<p align="center">
  WebGIS para prever, consultar e visualizar passagens de satélites sobre locais escolhidos.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/Flask-backend-000000?logo=flask&logoColor=white" alt="Flask">
  <img src="https://img.shields.io/badge/Leaflet-mapas-199900?logo=leaflet&logoColor=white" alt="Leaflet">
  <img src="https://img.shields.io/badge/SGP4-propaga%C3%A7%C3%A3o%20orbital-0B3D91" alt="SGP4">
  <img src="https://img.shields.io/badge/testes-114%20aprovados-brightgreen" alt="114 testes aprovados">
  <img src="https://img.shields.io/badge/Vercel-produ%C3%A7%C3%A3o-000000?logo=vercel&logoColor=white" alt="Vercel">
</p>

<p align="center">
  <img src="fase6/docs/images/geopass-orbita.gif" alt="Animação ilustrativa de órbita propagada por SGP4 sobre o mapa" width="720">
</p>
<p align="center"><em>Animação feita a partir do modelo de propagação SGP4. Não é telemetria e não é imagem real do satélite.</em></p>

## Sobre o Space Tech Bootcamp

Fiz o GeoPass como projeto de capstone do **Future Tech Leaders Brasil 2026 — Space Tech Bootcamp**. É uma capacitação online e gratuita em tecnologias espaciais, realizada no Brasil pela Agência Espacial Brasileira (AEB), pelo Programa das Nações Unidas para o Desenvolvimento (PNUD) e pelo UNDP Istanbul International Center for Private Sector in Development (UNDP ICPSD).

Dentro do programa, o projeto cai principalmente no eixo de dados geoespaciais. Na prática, eu junto três coisas: um lugar na Terra, dados orbitais públicos e uma previsão de horário. O resultado aparece num mapa interativo, que é onde a pessoa de fato usa.

## O problema

Elemento orbital é publicado em formato técnico. Quem baixa um arquivo desses não necessariamente consegue responder uma pergunta bem simples: **quando esse satélite passa sobre a minha cidade, ou sobre um ponto que eu escolher?**

Foi essa pergunta que eu tentei deixar fácil de responder. O GeoPass pega os elementos orbitais OMM da CelesTrak, propaga com o modelo SGP4 (via Skyfield, no servidor) e, para o observador escolhido, calcula a subida, o ponto de maior elevação e a descida. Também mostra elevação máxima, azimute e a época dos elementos que foram usados no cálculo.

Um cuidado que faço questão de deixar escrito: passagem aqui é geométrica. Quer dizer que o satélite passa do limite de elevação configurado para aquele observador. Só isso. Não garante que dê para ver a olho nu, porque aí entram iluminação do satélite, céu nublado, prédio na frente e por aí vai.


<p align="center">
<img src="fase6/docs/images/rep-passagem.png" alt="Curva de elevação de uma passagem" width="720">
</p>
<p align="center"><em>Uma passagem, do jeito que o GeoPass a enxerga: geometria acima de 10° de elevação. Curva ilustrativa — visibilidade a olho nu depende de céu, luz e horizonte.</em></p>

## Arquitetura em um olhar

```mermaid
flowchart LR
    CT[CelesTrak<br/>OMM em CSV + gzip] -->|gate de 2 h por conjunto| FL[Flask<br/>Skyfield / SGP4]
    FL --> DS[Dataset e passagens<br/>/api/dataset · /api/passes]
    FL --> LIVE[Rota da ISS<br/>/api/live/omm]
    DS --> UI[Interface Leaflet<br/>Mapa · Passagens · Rastreador]
    LIVE --> SJ[satellite.js no navegador]
    SJ --> AV[Aba Ao Vivo<br/>ISS estimada por SGP4]
    NOM[Nominatim<br/>busca de cidades] --> UI
    UI -->|Web Serial| ESP[ESP32<br/>resumo da passagem]
```

## Frescor dos elementos (a parte que mais me deu trabalho)

Essa foi a parte em que eu mais voltei atrás. No começo é tentador olhar a data em que o arquivo foi baixado e chamar aquilo de "atualizado". Não é. O que importa é a **época** dos elementos orbitais de cada satélite, ou seja, o instante para o qual aqueles elementos médios valem. Baixar hoje um elemento com época de três semanas atrás continua sendo um elemento de três semanas atrás.

Então cada satélite é classificado pela época real dele. Os cortes de 24 h e 72 h são escolha minha de desenho, não um limite que eu tenha fundamentado empiricamente — prefiro deixar isso dito.

| Idade desde a época | Classificação | Comportamento |
|---|---|---|
| ≤ 24 h | Recente | Exibido normalmente, com a idade informada |
| > 24 h e ≤ 72 h | Envelhecido | Exibido, mas com aviso dinâmico de idade |
| > 72 h | Antigo | Passagens sinalizadas; posição e trilha da ISS **bloqueadas** |
| Sem época / inválida / futura além de 300 s | Não classificável | Tratado à parte, nunca como "atual" |

```mermaid
flowchart TD
    A[Elementos recebidos] --> B{Época válida?}
    B -->|Não| X[Rejeitar / sinalizar<br/>nunca exibir como atual]
    B -->|Sim| C{Idade ≤ 72 h?}
    C -->|Sim| D[Classificar: recente ou envelhecido<br/>exibir com idade e origem]
    C -->|Não| E[Antigo: sinalizar passagens<br/>bloquear posição da ISS]
    E --> F{Gate de 2 h permite<br/>nova transferência?}
    F -->|Sim| G[Buscar elementos novos<br/>e validar a época recebida]
    F -->|Não| H[Servir snapshot identificado<br/>como contingência]
```

<p align="center"><em>Ilustração do ciclo de frescor (recente, envelhecido, antigo/bloqueado), gerada a partir das regras do modelo. Também não é telemetria.</em></p>


<p align="center">
<img src="fase6/docs/images/rep-frescor.png" alt="Faixas de frescor dos elementos" width="720">
</p>
<p align="center"><em>As três faixas de idade desde a época. Os limiares são escolha de desenho minha, não uma constante da natureza.</em></p>

## Como o projeto foi evoluindo

Eu fui construindo em fases e deixei cada uma na sua pasta, do jeito que foi entregue. Não reescrevi as fases antigas para parecer que o projeto nasceu pronto, porque não nasceu.

### Fase 1 — mapa e previsões iniciais

A primeira versão era bem direta: calculava previsões para localidades já configuradas, gravava tudo num JSON e a interface Leaflet mostrava localidades, trilhas terrestres, filtros e horários. A suíte de testes dessa época cobria basicamente o agrupamento dos eventos orbitais.

Funcionava, mas só para os lugares que eu tinha colocado no código.

### Fase 2 — busca geográfica e cálculo dinâmico

Aí entrou um servidor Flask. Com ele veio a busca de cidades pelo Nominatim e o recálculo para qualquer coordenada encontrada na busca ou clicada no mapa. Também coloquei escolha de fuso horário, sugestões regionais para o Brasil, cache da geocodificação e validações de entrada (essa parte eu subestimei no início, como sempre).

### Fase 3 — rastreador orbital simulado

Na terceira versão eu adicionei a trilha terrestre de um satélite selecionado. Dá para arrastar um marcador num controle de tempo, dar play e pause, enquadrar a rota inteira e voltar para o local do observador. O painel mostra o instante simulado em UTC e no fuso escolhido, e o subponto terrestre em latitude e longitude.

Importante: a trilha é calculada antes, a partir dos elementos disponíveis quando o dataset é gerado. **O rastreador não é ao vivo.** O marcador anda sobre pontos pré-calculados, ele não está mostrando onde o satélite está agora.

### Fase 4 — ESP32 pela serial local

Essa fase foi mais pela vontade de ver a passagem saindo da tela. Coloquei uma ponte pySerial no Flask local e um firmware em PlatformIO para o ESP32. A pessoa escolhe uma passagem e uma porta, o computador manda uma mensagem `NEXT` com os horários em UTC e a elevação máxima, o firmware valida os campos, imprime no Monitor Serial e responde `ACK`.

É opcional, claro. E os testes seriais simulam a comunicação, eles não substituem testar com a placa ligada na USB de verdade.

### Fase 5 — Web Serial e preparação para a Vercel

O problema da fase anterior é óbvio quando você tenta publicar: o servidor hospedado não tem acesso à USB de quem está usando. Então a comunicação com a placa foi para a **Web Serial API, no próprio navegador**. A pessoa autoriza a porta numa ação explícita, envia o resumo da passagem e recebe o `ACK` ali mesmo.

Nessa fase também entrou a configuração para rodar o Flask na Vercel, o script que gera a interface e os dados iniciais em `public/`, as camadas cartográficas e uma interface responsiva.

### Fase 6 — visualização orbital e evolução cartográfica

A Fase 6 é a versão atual. Ela junta o rastreamento orbital com o que já existia, sem jogar fora as fases anteriores.

O que entrou nela, sem ordem de importância:

- a vista **Ao Vivo** da ISS, com propagação SGP4 rodando no navegador a partir dos elementos OMM publicados;
- época, idade, origem e estado dos elementos aparecendo na interface, em vez de ficarem escondidos;
- atualização do dataset completo em runtime, direto da CelesTrak (`FORMAT=CSV` com gzip), com um gate de 2 horas por conjunto de dados. STATIONS e ISS têm gates independentes. Pedido de `refresh` não fura esse ciclo, e quando uma busca falha, as novas tentativas param conforme a classe do erro;
- a classificação de frescor pela época real de cada satélite (recente até 24 h, envelhecido até 72 h, antigo depois disso), com aviso dinâmico. Elemento antigo nunca é apresentado como "atual", e o `fetched_at` é registrado do jeito que aconteceu, sem recarimbar dado velho como se fosse novo;
- fallback para o último snapshot de build quando a CelesTrak falha, identificado como fallback;
- bloqueio da posição e da trilha da ISS quando os elementos passam de 72 horas. Isso é uma política operacional minha para o GeoPass, não um limite universal de precisão do SGP4, e prefiro deixar isso explícito;
- separação visual entre o rastro já percorrido e a previsão futura, um componente de trajetória compartilhado entre o Mapa e o Ao Vivo, normalização de longitude com tratamento da descontinuidade do antimeridiano e sincronização do marcador com a época do conjunto orbital;
- OpenStreetMap como camada inicial, Esri World Imagery como alternativa, mapa principal mais amplo, sidebar menor e painel de passagens recolhido;
- validação de payloads, cabeçalhos de segurança e mensagens de erro sem detalhe interno. Na geocodificação, erro de entrada (400) é diferente de falha do provedor (502/503/504), e a mensagem interna do parser não vaza para o usuário. Atribuição © OpenStreetMap contributors mantida;
- configuração padrão de build, entrypoint Python e rewrite das APIs para a Vercel.

Não tem aba de globo 3D separada. Pensei nisso em algum momento, mas todos os mapas continuam sendo Leaflet padrão, o que mantém consistência e facilita a implantação.

#### Imagens da Fase 6

<p align="center">
<img src="fase6/docs/images/GeoPass-Mapa-Desktop.png" alt="Mapa orbital do GeoPass em desktop" width="720">
</p>

<p align="center">
  <img src="fase6/docs/images/GeoPass-Ao-Vivo.png" alt="Vista Ao Vivo do GeoPass" width="720">
</p>

### Linha do tempo, resumindo

| Fase | O que entrou |
|---|---|
| 1 | Mapa e previsões em JSON, para localidades fixas |
| 2 | Flask, busca no Nominatim e clique no mapa |
| 3 | Rastreador com trilha pré-calculada (simulação, não ao vivo) |
| 4 | ESP32 via pySerial, rodando local |
| 5 | Web Serial no navegador e preparação para a Vercel |
| 6 | Ao Vivo da ISS por SGP4 e a governança de frescor |

## Estrutura do repositório

```
README.md                         este arquivo
RELATORIO_TESTES.txt              registros gerais de testes
fase1/                            mapa e previsões iniciais
fase2/                            busca geográfica e cálculo dinâmico
fase3/                            rastreador orbital simulado
fase4/                            integração serial local com ESP32/PlatformIO
fase5/                            Web Serial e preparação para build Vercel
fase6/                            visualização orbital e evolução cartográfica
```

Cada pasta tem seus arquivos, testes, dependências e o README daquela etapa. Para rodar a versão atual, entra em `fase6/` e segue o [`fase6/README.md`](fase6/README.md).

## Tecnologias e fontes de dados

Backend em Python com Flask e Skyfield/SGP4. Interface em JavaScript puro com Leaflet (sem TypeScript, foi uma escolha para manter a interface simples de manter). Firmware em C++/Arduino com PlatformIO.

Os elementos orbitais vêm da [CelesTrak](https://celestrak.org/). A busca de cidades usa o [Nominatim](https://nominatim.org/), respeitando a [política de uso](https://operations.osmfoundation.org/policies/nominatim/) dele. As camadas do mapa são [OpenStreetMap](https://www.openstreetmap.org/) e [Esri World Imagery](https://www.arcgis.com/), com as atribuições visíveis na interface.

Na Fase 6 a propagação no navegador usa módulos locais do [satellite.js](https://github.com/shashwatak/satellite-js). Se for redistribuir o projeto, mantém as licenças e atribuições dos componentes vendorizados.

## Como rodar

Para a versão mais recente:

```bash
cd fase6
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python scripts/vercel_build.py
python server.py
```

Depois abre `http://127.0.0.1:8000/` no navegador.

Para atualizar o dataset orbital manualmente:

```bash
python scripts/build_dataset.py --refresh
```

Na versão publicada, o mapa consulta `GET /api/dataset` antes de cair para o arquivo estático. Na prática isso quer dizer que um push novo atualiza código e snapshot de contingência, mas não é ele que renova os elementos orbitais: quem faz isso é a função Flask, consultando a CelesTrak em runtime e respeitando o gate de 2 horas por conjunto. Se a fonte externa estiver fora do ar, ou se o gate ainda não liberou uma nova transferência, a resposta vem identificada como snapshot de contingência e a interface mostra o estado e a idade dos elementos. Sem fingir que é dado atual.

Uma limitação honesta dessa proteção: ela é por instância, complementada pela CDN (o que eu classifico como classificação B). Não existe garantia global de uma única transferência entre instâncias serverless, e uma transferência por instância fria pode acontecer. Para garantir isso de verdade eu precisaria de infraestrutura compartilhada ou de um processo agendado único, e eu ainda não adotei nenhum dos dois.

## Testes

Na Fase 6:

```bash
cd fase6
python -m unittest discover -s tests -p 'test_*.py' -q
node scripts/test_trajectory.mjs
node scripts/test_live_track.mjs
node scripts/test_live_freshness.mjs
python scripts/verify_live_parity.py
python scripts/vercel_build.py
```

Hoje são 114 testes Python aprovados, rodando sem rede externa (mocks e fixtures), mais os scripts Node de trajetória, antimeridiano e frescor dos elementos OMM, e a verificação de paridade entre satellite.js e Skyfield. Os testes cobrem, entre outras coisas, a classificação de frescor por época, o gate de 2 horas, a rejeição de época antiga ou inválida mesmo quando a resposta vem com HTTP 200, os cabeçalhos de cache da rota da ISS e o tratamento de erros da geocodificação.

Na parte visual, a inspeção mais recente foi na aba Ao Vivo, no Preview e em produção, confirmando que a posição é bloqueada com elementos acima de 72 horas. A verificação visual completa das seis abas na versão atual ainda está pendente, não vou fingir que já fiz.

Detalhes no [relatório de auditoria da Fase 6](fase6/RELATORIO_AUDITORIA_FASE6.md).

## Implantação na Vercel

Dentro de `fase6/`:

- `vercel.json`, com o comando de build, a saída `public/`, runtime Python 3.12 e o rewrite de `/api/*`;
- `api/index.py`, que exporta `server.app`;
- `scripts/vercel_build.py`, que gera o snapshot inicial e a saída estática;
- `server.py`, que recalcula o dataset completo sob demanda, respeitando o gate de 2 horas por conjunto;
- e o snapshot local, para quando uma fonte externa não estiver disponível. O build local medido levou cerca de 3,5 s (mediana das repetições locais).

A aplicação está publicada na Vercel, com deployment de produção ativo a partir da branch `main`. Publicada não quer dizer validada por completo: a aba Ao Vivo foi inspecionada em produção e, no estado atual, a posição da ISS continua indisponível com um snapshot de contingência antigo, enquanto a recuperação automática com elementos frescos em runtime está em diagnóstico (falo disso nos limites, abaixo). O bloqueio acima de 72 horas está funcionando como projetado. Nenhum dado antigo aparece como posição atual, que era o comportamento que eu mais queria evitar.

Na rota da ISS (`/api/live/omm`), quem decide a validade é a época dos elementos. Época antiga força uma busca em runtime sob o gate de 2 horas, resposta com época antiga ou inválida é rejeitada mesmo com HTTP 200, e o cache HTTP nunca passa da validade orbital restante: TTL ≤ 0 vira `no-store`, sem mínimo artificial e sem `stale-while-revalidate` nessa rota.

## Resultados experimentais

Os experimentos abaixo rodaram sobre elementos congelados na versão experimental do projeto; repetir na versão atual da `main` ainda está na minha lista, então leia os números como avaliação daquela versão, não como garantia da versão publicada. Eles medem a consistência do mesmo modelo SGP4 entre implementações diferentes. Não medem a precisão física da posição real do satélite, e eu faço questão de não misturar as duas coisas.

| Experimento | Cenário | Resultado |
|---|---|---|
| E2 — consistência de passagens | 163 passagens em 72 h, 7 observadores (incl. antimeridiano ±179,9° e 65°N), 3 vias de cálculo | p95 da diferença de horários (subida/pico/descida) ≤ 2 s; p95 da diferença de elevação 0,029°; diferença máxima de posição TEME ~0,2 m (n=39; satélites LEO do cenário) |
| E4 — custo do build | Dataset local, 17 satélites, repetições locais | Build mediano ~3,5 s; saída ~1,08 MB |
| Paridade navegador × servidor | satellite.js × Skyfield, mesmos elementos | Diferença de posição ~0,62 m |
| Suíte automatizada | Mocks e fixtures, sem rede externa | 114 testes Python aprovados + scripts Node |

Algumas contas que dá para derivar desses números, válidas só para esse cenário experimental (não extrapola para produção):

- 163 passagens em 72 h dão umas **2,3 passagens por hora** somando os 7 observadores, ou seja, cerca de 23 passagens por observador nas 72 h.
- O build de ~3,5 s para 17 satélites dá **~0,2 s por satélite** no ambiente local onde eu medi.
- E ~1,08 MB divididos por 17 dão uns **64 KB por satélite** na saída gerada.


<p align="center">
<img src="fase6/docs/images/rep-e2.png" alt="Consistência entre vias SGP4 no E2" width="720">
</p>
<p align="center"><em>E2 em um olhar: três vias de cálculo do mesmo modelo concordando. Consistência computacional, não precisão contra o céu real.</em></p>

<p align="center">
<img src="fase6/docs/images/rep-e3.png" alt="Degradação medida no E3" width="720">
</p>
<p align="center"><em>E3: o erro ao propagar elementos velhos não cresce de forma comportada — foi isso que me convenceu a tratar os 72 h como política, não como física.</em></p>

## Como ler esses números

| Termo | O que significa aqui | O que **não** significa |
|---|---|---|
| Posição estimada (SGP4) | Propagação matemática a partir de elementos OMM publicados | Telemetria transmitida pelo satélite |
| Passagem geométrica | Elevação acima do limiar configurado (10°) para o observador | Garantia de ver a olho nu |
| Consistência (E2) | Implementações do mesmo modelo concordam entre si | Posição fisicamente exata |
| Idade dos elementos | Tempo desde a **época** dos elementos médios | Tempo desde o download |
| Ao Vivo | Recálculo local contínuo da estimativa da ISS | Vídeo ou dado em tempo real da estação |

## Limites do protótipo

Prefiro listar isso aqui do que deixar alguém descobrir sozinho:

- CelesTrak, Nominatim, OpenStreetMap e Esri são serviços externos. Podem cair, aplicar rate limit ou mudar de política.
- A posição do Ao Vivo é uma estimativa SGP4, dependente da época e da qualidade dos elementos OMM. Não é telemetria.
- As passagens são geométricas. Não modelam nuvem, iluminação, obstáculo local nem magnitude aparente.
- O Rastreador anda sobre uma trilha pré-calculada. Não confunde com a vista Ao Vivo, são coisas diferentes e eu tentei deixar isso claro na interface também.
- A parte física com o ESP32 depende de hardware compatível, permissão do usuário e um navegador com Web Serial.
- Em produção, a posição da ISS no Ao Vivo segue indisponível com o snapshot de contingência antigo, e a recuperação automática com elementos frescos em runtime está em diagnóstico. Entre mostrar posição vencida como atual e bloquear, eu prefiro bloquear.
- A proteção de frequência à CelesTrak é por instância mais CDN (classificação B), sem garantia global entre instâncias serverless.
- O repositório ainda não tem licença formal. Por isso eu não descrevo o projeto como código aberto.

## Conclusões

O que o GeoPass mostra, no fim, é que dá para juntar numa interface WebGIS em português, centrada no observador, dados orbitais públicos (OMM da CelesTrak), propagação SGP4 no servidor com Skyfield e no navegador com satellite.js, busca geográfica e mapa interativo. E dá para fazer isso tratando o frescor do dado como parte do problema, não como detalhe: cada satélite é classificado pela época real dos elementos, dado antigo é sinalizado ou bloqueado, e estimativa, simulação, passagem geométrica e visibilidade a olho nu são tratados como coisas distintas, porque são.

Nos números: as 163 passagens calculadas por vias independentes de implementação do mesmo modelo SGP4 concordaram com p95 de diferença de horários de até 2 s. Consistência computacional, de novo, não precisão física. O build do dataset custou cerca de 3,5 s no ambiente local medido.

Os limites também são parte do resultado, e eu não quero escondê-los atrás dos números bons. Não há garantia de precisão física nem de visibilidade a olho nu. O limite de 72 horas do Ao Vivo é uma política operacional minha, ainda sem fundamentação empírica própria. A proteção de frequência ao provedor não é global entre instâncias. A recuperação da ISS em produção está em diagnóstico. Não fiz estudo com usuários, então não posso afirmar impacto educacional. E o repositório segue sem licença formal.

O que eu faria a seguir, nessa ordem mais ou menos: definir a licença do repositório, fechar o diagnóstico e a recuperação automática dos elementos da ISS em produção, coletar elementos ao longo do tempo para fundamentar empiricamente a política de idade, e só depois, com aprovação ética, avaliar a ferramenta com usuários de verdade.

## Documentação da Fase 6

- [README da Fase 6](fase6/README.md)
- [Auditoria final](fase6/RELATORIO_AUDITORIA_FASE6.md)
- [Auditoria cartográfica](fase6/RELATORIO_CARTOGRAFIA.md)
- [Reconstrução das trajetórias](fase6/RELATORIO_TRAJETORIAS.md)

## Autor

**Luiz Gustavo de Barros e Silva Santos**
Future Tech Leaders Brasil — Space Tech Bootcamp 2026.
