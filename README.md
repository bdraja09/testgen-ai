# TestGen AI

Outil en ligne de commande pour transformer les exigences Petclinic en cas de test et les exporter vers des outils de gestion. Python 3.10 ou plus est requis. L'application ne contient pas de serveur web.

## Configuration du backend OpenAI

Le backend est `openai_compatible`. La configuration par defaut utilise le modele `gpt-6.1-terra` et l'endpoint `https://api.openai.com/v1`. La cle est lue depuis `.env` avec le nom indique par `llm.api_key_env` dans `config.yaml`. Sa valeur n'est jamais ecrite dans les journaux, les metadonnees de run ou le cache.

1. Creez une cle API dans le projet voulu sur https://platform.openai.com/api-keys.
2. Verifiez que la facturation API et les credits sont actifs. La facturation API est distincte d'un abonnement ChatGPT; les limites dependent du projet et du compte.
3. Dans `.env`, definissez `LLM_API_KEY=<votre_cle>`. Ne mettez pas de guillemets et ne commitez jamais ce fichier. `.gitignore` exclut `.env`.
4. Dans `config.yaml`, gardez `api_key_env: LLM_API_KEY`, `backend: openai_compatible`, le modele autorise et l'endpoint du fournisseur. Pour OpenAI, l'URL de base est `https://api.openai.com/v1`; n'ajoutez pas `/chat/completions`.
5. Lancez `python -m testgen ping --config config.yaml`. Le ping verifie l'acces a l'API, mais ne confirme pas que la generation est autorisee ou que des credits sont disponibles.

Les erreurs 429 peuvent signaler une limite de debit ou un quota/credit indisponible; verifiez la facturation et les limites du projet avant de relancer. Les erreurs 5xx sont retentees puis indiquent le code HTTP.

Liens officiels :
- Cles API : https://platform.openai.com/api-keys
- Modeles : https://developers.openai.com/api/docs/models
- Tarifs API : https://developers.openai.com/api/docs/pricing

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

La generation produit au plus cinq cas par appel et continue par lots jusqu'a ce que le modele signale que les partitions sont couvertes. Chaque lot est valide separement; si un lot echoue apres les tentatives de correction, aucun cas de cette exigence n'est ajoute au resultat. Les prompts, reponses et erreurs sont conserves dans `raw/generate/<ID-exigence>/`.

    python -m testgen generate --config config.yaml --run-dir output/runs/<nom-du-run> --only PC-001

## Valider, dedoublonner, executer et mesurer

Les commandes suivantes reprennent le dossier de run existant. `validate` ecrit les cas acceptes et rejetes, `deduplicate` applique les signatures exactes puis le seuil de similarite (0,90 par defaut), et `materialize` convertit les specifications abstraites en valeurs concretes.

    python -m testgen validate --config config.yaml --run-dir output/runs/<nom-du-run>
    python -m testgen deduplicate --config config.yaml --run-dir output/runs/<nom-du-run>
    python -m testgen materialize --run-dir output/runs/<nom-du-run>

`run-tests` cible uniquement `localhost` ou une adresse loopback. Demarrez d'abord l'API PetClinic a l'adresse configuree dans `sut.base_url`. Les cas sans preconditions non automatisees et sans authentification configurée peuvent etre executes; les lectures `GET` et la creation `POST /owners` sont prises en charge. La creation d'un owner est suivie d'un `DELETE` de nettoyage. Les operations modificatrices non gerees, les profils d'authentification non anonymes et les preconditions manuelles ressortent comme `SKIPPED`; les cas ambigus ressortent `A_ARBITRER`. Chaque resultat et erreur est conserve dans `execution_results.json` et `execution_report.json`.

    python -m testgen run-tests --config config.yaml --run-dir output/runs/<nom-du-run>

Les metriques calculent le taux d'acceptation, le rappel sur `reference/reference_cases.csv` et la non-redondance. Pour comparer deux runs, calculez les metriques de chacun puis comparez-les.

    python -m testgen metrics --config config.yaml --run-dir output/runs/<nom-du-run>
    python -m testgen compare --before-run output/runs/<run-avant> --after-run output/runs/<run-apres>

La commande `all` enchaine triage, generation, validation, dedoublonnage, materialisation, export, execution locale et metriques. Elle necessite une cle API LLM dans `.env` et un serveur PetClinic local demarre. Sans `--only`, elle tente toutes les exigences que le triage classe comme testables; selectionnez des exigences pour limiter le cout et la duree.

    python -m testgen all --config config.yaml --run-dir output/runs/<nouveau-run> --only PC-005,PC-008,PC-010

Le rapport d'ensemble se trouve dans `all_report.json`. Une commande peut retourner un code non nul si des cas sont rejetes, echouent a l'execution, ou si le SUT local est inaccessible; les rapports d'etapes restent la source de detail.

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
