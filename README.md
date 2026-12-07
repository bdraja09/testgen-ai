# TestGen AI

Outil en ligne de commande pour transformer les exigences Petclinic en cas de test et les exporter vers des outils de gestion. Python 3.10 ou plus est requis. L'application ne contient pas de serveur web.

## Configuration du backend Qwen

Le backend est openai_compatible. La cle est lue depuis .env a l'aide du nom indique par llm.api_key_env dans config.yaml. Sa valeur n'est jamais ecrite dans les journaux, les metadonnees de run ou le cache.

1. Choisissez un fournisseur qui expose Qwen via l'API OpenAI-compatible. Pour Alibaba Cloud Model Studio, connectez-vous a la console Model Studio, ouvrez la gestion des API keys et creez une cle dans le workspace et la region ou vous utiliserez le modele.
2. Choisissez une region et son endpoint OpenAI-compatible. La cle et l'endpoint doivent correspondre a la meme region et au meme workspace. Endpoints publics DashScope : Beijing https://dashscope.aliyuncs.com/compatible-mode/v1 ; Singapore https://dashscope-intl.aliyuncs.com/compatible-mode/v1 ; US Virginia https://dashscope-us.aliyuncs.com/compatible-mode/v1. Les endpoints dedies au workspace sont aussi disponibles ; utilisez l'API Host indique dans la console.
3. Dans .env, definissez LLM_API_KEY=<votre_cle>. Ne mettez pas de guillemets et ne commitez jamais ce fichier. .gitignore exclut .env.
4. Dans config.yaml, gardez api_key_env: LLM_API_KEY, choisissez backend: openai_compatible, le nom de modele disponible dans votre region et base_url de cette meme region. base_url se termine par /compatible-mode/v1 ; n'ajoutez pas /chat/completions.
5. Lancez python -m testgen ping --config config.yaml. La sortie donne le modele, l'URL sans cle et la latence.

La configuration actuelle peut pointer vers un fournisseur tiers. Pour utiliser Model Studio, remplacez base_url et model par les valeurs correspondantes de votre compte. Une erreur 401 indique souvent une cle absente/invalide ou un decalage entre cle, region, endpoint et workspace. Les erreurs 429 reessaient avec backoff ; les erreurs 5xx reessaient puis indiquent le code HTTP.

Liens officiels :
- Creer une API key : https://help.aliyun.com/en/model-studio/get-api-key
- Endpoints regionaux : https://help.aliyun.com/en/model-studio/base-url
- Qwen via l'API OpenAI-compatible : https://help.aliyun.com/en/model-studio/compatibility-of-openai-with-dashscope

## JSON, reproductibilite et cache

Les requetes demandent le mode JSON avec response_format: {"type":"json_object"} et le prompt mentionne explicitement JSON. Si le fournisseur rejette ce parametre, le client reessaie sans response_format puis extrait le JSON d'une reponse brute ou d'un bloc Markdown json.

Chaque dossier de run contient run.json avec le backend, le nom exact du modele, base_url, la temperature, le seed et les parametres de generation. La cle API n'y figure jamais.

Le cache disque est desactive par defaut. Pour l'activer, reglez llm.cache.enabled dans config.yaml. Par defaut les fichiers sont dans .cache/llm/. La cle de cache est le SHA-256 du prompt, du modele et des parametres de requete. Les fichiers ne contiennent pas la cle API.

## Installation et commandes

    py -3.10 -m venv .venv
    .venv/Scripts/Activate.ps1
    python -m pip install -r requirements.txt
    python -m testgen ping --config config.yaml
    python -m testgen triage --config config.yaml --ignore-hint

Le ping appelle l'endpoint de liste des modeles sans envoyer de prompt. Les tests utilisent des reponses HTTP simulees et ne necessitent pas de cle API.


## Exporter les cas

L'export prend les cas retenus du run apres validation et dedoublonnage : `deduplicated.json` en priorite, puis `dedup.json`, `validated_cases.json` ou `cases.json`. Il produit uniquement `testcases.csv` (UTF-8 avec BOM), `testlink.xml` et le rapport requis `export_report.json`.

    python -m testgen export --run-dir output/runs/<nom-du-run>
    python -m testgen export --run-dir output/runs/<nom-du-run> --delimiter ";"

Le rapport donne les nombres exportes par format et par exigence, les cas ignores avec leur raison, les exigences NON_TESTABLE et le modele enregistre pour le run.

## Importer dans TestLink

1. Connectez-vous a TestLink, selectionnez le projet existant dans la liste des projets, puis ouvrez **Specification > Test Specification**.
2. Dans l'arborescence a gauche, selectionnez le dossier parent ou les suites importees doivent apparaitre (souvent la suite racine du projet).
3. Dans le panneau d'actions de la suite, choisissez **Import Test Suite** (l'intitule ou l'icone peut varier selon la version). Selectionnez `testlink.xml`, gardez le format XML et lancez l'import.
4. Pour importer uniquement des cas dans une suite deja selectionnee, utilisez plutot l'action **Import Test Cases** de cette suite. Le fichier produit contient une hierarchie de suites par exigence ; choisissez l'import de suite pour la conserver.
5. Apres l'import, ouvrez les suites `PC-001`, `PC-002`, etc. et verifiez le nombre de cas, les titres, les preconditions, les mots-cles et chaque etape avec son resultat attendu. Comparez les comptes a `export_report.json`.
6. Si TestLink signale des doublons, choisissez explicitement l'action voulue dans son formulaire. Si l'import echoue, verifiez le message, le dossier parent et le format XML avant de recommencer.


## Bornes du CSV utilisees pour les essais

Les bornes ci-dessous sont extraites de `data/exigences_petclinic_brouillon.csv`. Pour les longueurs min/max, les valeurs de test sont min-1, min, min+1, max-1, max et max+1. Une valeur hors plage reste materialisable afin de tester la partition invalide. Les bornes de PC-016 sont calculees a partir de `ROLE_` (5 caracteres), une lettre initiale et 1 a 74 caracteres supplementaires.

| Exigence | Bornes / partition mesuree |
|---|---|
| PC-001 | Prenom : 1..30 caracteres ; 1..3 mots |
| PC-002 | Nom : 1..30 caracteres ; 1..3 mots ; point final accepte |
| PC-003 | Adresse : 1..255 caracteres ; pas uniquement des espaces |
| PC-004 | Ville : 1..80 caracteres ; pas uniquement des espaces |
| PC-005 | Telephone : exactement 10 chiffres (9, 10, 11 pour les limites proches) |
| PC-006 | Index de page a partir de 0, sans maximum indique ; taille 1..100 |
| PC-007 | Nom d'animal : 1..30 caracteres ; 1..3 mots |
| PC-008 | Date : aujourd'hui-50 ans a aujourd'hui inclus ; demain invalide, hier et -50 ans -1 jour comme limites exterieures |
| PC-009 | Description de visite : 1..255 caracteres ; pas uniquement des espaces |
| PC-010 | Date de visite obligatoire ; aucune borne numerique indiquee |
| PC-011 | Prenom et nom de veterinaire : chacun 1..30 caracteres ; 1..3 mots |
| PC-012 | Nom de specialite : 1..80 caracteres |
| PC-013 | Nom de type d'animal : 1..80 caracteres |
| PC-014 | Nom d'utilisateur : 1..80 caracteres |
| PC-015 | Mot de passe : 1..80 caracteres |
| PC-016 | Role : longueur totale 7..80 caracteres (ROLE_ + lettre majuscule + 1..74 caracteres) |
| PC-017 | Regles d'autorisation par role et operation ; aucune borne de longueur indiquee |
| PC-018 | Autorisation d'ajout de visite par role ; aucune borne de longueur indiquee |
| PC-019 | Temoin vague non testable ; aucune borne mesurable indiquee |
| PC-020 | Temoin vague non testable ; aucune borne mesurable indiquee |
| PC-021 | Temoin vague non testable ; aucune borne mesurable indiquee |

Les caracteres interdits sont places en remplacant le caractere a la position zero-based indiquee, ce qui conserve la longueur exacte demandee. Le resultat du materialiseur est deterministe. Pour les dates, `offset_years` applique un decalage calendaire et ramene le jour au dernier jour du mois si necessaire (par exemple, le 29 fevrier devient le 28 fevrier lors d'un decalage vers une annee non bissextile). `materialize_body` omet les champs `absent` et garde les champs `null` a `null`.
