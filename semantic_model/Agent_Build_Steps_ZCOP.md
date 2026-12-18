# Copilot Studio agent on the ZCOP_Model semantic model

Goal: a chat agent that answers staffing, open-demand (OIR), movement and forecast questions from the published `ZCOP_Model`, using each user's own Power BI permissions.

## 0. Decide first (5 minutes)

| Decision | Recommendation |
|---|---|
| **Forecast revenue visibility.** The model has no row-level security today, so anyone with access to the model can query revenue through the agent. | Either (a) share the model/agent only with the approved revenue group, or (b) add an RLS role before publishing (section 2). Do not skip this. |
| Agent route | **Route A (below): Copilot Studio + Power BI "Run a query against a dataset" tool.** Works with a Pro/PPU/Premium workspace. Route B (Fabric data agent on the model) needs Fabric capacity F2+ or P1+; use it later if you want less prompt work. |

## 1. Prerequisites (owner: you / admin)

1. Power BI workspace for the model (Pro, PPU or capacity). Note the **workspace name** and **semantic model name**.
2. Tenant setting **"Dataset Execute Queries REST API"** enabled (Power BI admin portal > Tenant settings). Without it the tool returns 403.
3. Copilot Studio licence (or Microsoft 365 Copilot extensibility) for the builder; users need **Build** permission on the semantic model (Read alone is not enough for the query tool) and a Copilot Studio/Teams channel route.
4. The model must refresh without your laptop: see section 2, step 3 (gateway or SharePoint source).

## 2. Publish the model

1. Open the saved `ZCOP_Model.pbip` in Desktop > **Publish** > choose the workspace. Name it `ZCOP_Model`.
2. (If you chose RLS) Desktop > Modeling > Manage roles: create role `ForecastViewers` with a table filter on `Forecast` of `FALSE()` and add a second role `ForecastApproved` with no filter; in the service, put only approved people in `ForecastApproved` and everyone else in `ForecastViewers`. Test with "View as". (Alternative: a `PI_RevenueAccess` list with `USERPRINCIPALNAME()`.) Note: users in no role see nothing, so every user must be in one role.
3. **Data source.** The model reads local folder `...\model_feed`. The service cannot. Pick one:
   * Move `model_feed` to a SharePoint/OneDrive library, change the `FeedFolder` source to `SharePoint.Files(...)` (see the M snippet in `delta_loader\Enhancement_Plan_ZCOP_Model.md`), republish, set credentials, schedule refresh; or
   * Install an on-premises data gateway on a machine that holds the folder and map the folder source.
4. Refresh once in the service and confirm no errors.
5. Copy the **Workspace ID** and **Dataset (semantic model) ID** from the model's settings URL (`.../groups/<workspaceId>/datasets/<datasetId>/...`). You need them in step 4.

## 3. Create the agent

1. copilotstudio.microsoft.com > **Create** > **New agent** > skip the wizard (Configure).
2. Name: `Chitragupt`. Description: "Answers headcount, open-demand, movement and forecast questions for the TD Bank account from the ZCOP semantic model."
3. **Instructions:** paste the prompt in section 6 in full.
4. Orchestration: *Generative*. Model: the default or the latest available. Web search: **off**. General knowledge: **off** (so it does not invent numbers).
5. Authentication: **Authenticate with Microsoft** (so user credentials flow to Power BI).

## 4. Add the query tool

1. Agent > **Tools** > **Add a tool** > search **Power BI** > choose **Run a query against a dataset**.
2. Connection: sign in with your account; set **"Use end-user credentials"** (user-authenticated) so each user's permissions and RLS apply. Publish the agent before testing this setting.
3. Tool name: `Run DAX query`. Description (important, the agent reads it):
   "Runs a DAX EVALUATE query against the ZCOP_Model semantic model and returns rows. Use for any number about headcount, billing, open roles, ramp-up/ramp-down or forecast revenue. Never guess a number; always call this tool."
4. Inputs: set **Workspace** and **Dataset** to the values from section 2 (fixed values, not asked from the user). Leave **Query** as dynamic ("Fill using AI") with description: "A complete DAX query starting with EVALUATE. Use only tables, columns and measures listed in the agent instructions."
5. Add the tool completion setting: "Don't ask the user to confirm".
6. **Second tool, SharePoint "Get items"** (opportunities):
   * Add a tool > search **SharePoint** > **Get items**. Name it `Get opportunities`.
   * Site address: `https://wipro365.sharepoint.com/sites/TDBank-Ops`. List name: **`PI_Opportunity`** (the cleaned opportunity list, built by the Power Automate flow from the source list `ProactiveOpps`). Key fields: `ExternalOpportunityID` (the OPP ID used in OIR and staffing), `ExternalIDStatus`, `OpportunityName`, `OpportunityStage`, `OpportunityCategory`, `IsActiveOpportunity`, `Probability`, `ExpectedClosureDate`, `TentativeStartDate`, `TentativeEndDate`, `EngagementManager`, `DeliveryManager`, `CPOwner` (account executive), `ServiceLineOwner`, `ForecastHC`, `NextAction`, `NextActionDate`.
   * Connection: use the **end-user's credentials**, so SharePoint permissions decide who sees contract value and revenue columns.
   * Inputs: leave **Filter Query** and **Top Count** to be filled by the agent. Filter Query is an OData filter on column internal names (for example `substringof('rebate', Opportunity)`; use `Opportunity eq 'name'` for an exact match); Top Count: 20.
   * Description: "Reads opportunities (stage, dates, account executive, engagement manager, delivery manager, ExternalOpportunityID) from the PI_Opportunity SharePoint list. Use for any question about an opportunity. Return ExternalOpportunityID so demands can be looked up in the model."
   * **Data to finish:** `PI_Opportunity` already has the ID column, but only about 10 of 51 rows hold a real OPP ID; the rest are build placeholders (`ExternalIDStatus = BUILD_PLACEHOLDER`, ID starting `BUILD-TEST`). Replace them with the real IDs (OIR `OPP_ID` / staffing `OPPORTUNITY_ID`), and set `ExternalIDStatus` to a non-placeholder value. Four OPP IDs on OIR demands are not in the list at all (OPP000098102, OPP000605235, OPP000656357, OPP000726726); add those opportunities.
   * The list is small (about 50 items), so the 5,000-item view threshold does not apply.
7. Optional third tool, **Get datasets / Refresh dataset**: leave out. Refresh is scheduled.

## 5. Test (before sharing)

Ask these in the Test pane. Expected values (24-Nov staffing, 25-Nov OIR, 23-Nov movement):

| # | Question | Expected |
|---|---|---|
| 1 | What is our current headcount? | 1,927 (as of 24-Nov-2026) |
| 2 | Onsite vs offshore headcount? | 719 onsite / 1,012 offshore |
| 3 | What is billable headcount? | 1,915.75 |
| 4 | How many open roles are there? | 135 (OIR of 25-Nov) |
| 5 | How many are older than 30 days? | 38 |
| 6 | How many roles were deleted in the latest OIR? | 12 |
| 7 | How many ramp-ups and ramp-downs on the latest day? | RU 0, RD 2 (23-Nov) |
| 8 | What is confirmed forecast revenue? | 44,161,554 USD |
| 9 | Forecast revenue and headcount for Kalidass R | 9,210,779 and 433 |
| 10 | Revenue by month | Oct, Nov, Dec rows, total 44,349,932 |
| 11 | Headcount trend in April | Uses `DATA_combined` per date; April has data |
| 12 | What was headcount on 10-Jun? | Must say: no data for that period (22 May to 30 Jun not loaded) |
| 13 | Show the opportunity "<name from the list>" | Row read from the SharePoint list (stage, closure date, start date, account executive, engagement/delivery manager) |
| 14 | What open demands does that opportunity have, and who are the PM / TM / EM / DM? | Uses the opportunity's ExternalOpportunityID, then OIR rows for that ID; says so if the ExternalOpportunityID is blank |
| 15 | When does the demand start compared with the opportunity start? | Shows both dates and the difference in days, from the two sources |
| 16 | Which CIO / VP / AVP are above the people on that opportunity? | OrgMap rows for the staffing linked to the opportunity's ExternalOpportunityID, with headcount |
| 17 | Ask something outside the data (e.g. attrition rate) | Must say it is not available, not guess |

### Test opportunities (real IDs)

These 10 opportunities have real OPP IDs that match the OIR file of 25-Nov-2026 and the staffing of 24-Nov-2026. Use them for tests 13 to 16. "Open roles" = active demands in the 25-Nov OIR; "HC" = distinct staffed people on that opportunity ID on 24-Nov; the dates come from `PI_Opportunity` (opportunity start) and OIR `DEM_ST_DATE` (earliest open demand start).

| OPP ID | Opportunity (as in PI_Opportunity) | Stage | Open roles | HC | Opp start | Earliest demand start | Gap (days) | Account exec / Engagement mgr / Delivery mgr | Demand PM / TM / EM / DM (examples) | Top CIO by HC |
|---|---|---|---|---|---|---|---|---|---|---|
| OPP000749932 | Salesforce POD | (blank) | 2 | 3 | 2026-08-01 | 2026-12-01 | 122 | Adi Jain / Rahul Hatalkar / Amudha | Amarender Goud Macha / Ranjith Ravindranath / Gaurav Gill / Ranjith Ravindranath | Salim Jivraj (2) |
| OPP000713371 | Underwriting Mythos | Pitch + DLG | 5 | 76 | 2026-09-15 | 2026-11-20 | 66 | Adi Jain / Amul Tyagi / Hardik Sanghavi | Sumit Jain / Prabhakar Rao Pateti / Nisarg Shah / Prabhakar Rao Pateti | Sophia Leung (67) |
| OPP000746445 | C&CA demands | DLG | 5 | 13 | 2026-10-01 | 2026-11-17 | 47 | Adi Jain / Amul Tyagi / Hardik Sanghavi | Salil Sardesai / ABHISHEK AICH / Sumanth Gali / Hardik Sanghavi | Kiran Vuppu (13) |
| OPP000502619 | Apigee onboarding | Proposal | 7 | 180 | 2026-08-15 | 2026-11-24 | 101 | Adi Jain / (blank) / Hardik Sanghavi | Sumit Jain, Balram Choudhary / Prabhakar Rao Pateti / Nisarg Shah / Prabhakar Rao Pateti | Sophia Leung (105) |
| OPP000602366 | TDS DealTraxx | DLG | 9 | 105 | 2026-10-01 | 2026-11-01 | 31 | Vasu Vishwanadhula / Mukund Deshpande / Hardik Sanghavi | RUPESH SAINI / Hardik Sanghavi / Mukund Deshpande / Hardik Sanghavi | Morgan Klein-Macneil (98) |
| OPP000670548 | Broadridge Data Modernization | DLG | 12 | 197 | 2026-07-15 | 2026-10-21 | 98 | Adi Jain / Amul Tyagi / Hardik Sanghavi | Ritu Mahipal, DEBA PANDA, Richa Nelson Kharat / Ganesh G / Nisarg Shah / Ganesh G | Sarita Bakst (107) |
| OPP000429186 | TDM | DLG | 13 | 79 | 2026-11-01 | 2026-11-23 | 22 | Adi Jain / (blank) / Hardik Sanghavi | Suraj Dhanaji Patil / AMIT GOYAL / Ashok Samudrapandian / AMIT GOYAL | Kiran Vuppu (73) |
| OPP000551539 | TD CA - AI2 | DLG | 12 | 203 | 2026-06-20 | 2026-10-11 | 113 | Adi Jain / Nisarg Shah / Ganesh G | SRIJANA BHARDWAJ / Amol Mulay / Chandra Jha / Amol Mulay | Kiran Vuppu (159) |
| OPP000594972 | TD CA | DLG | 14 | 48 | 2026-07-15 | 2026-10-22 | 99 | Adi Jain / Nisarg Shah / Ganesh G | Dhilip Kumar R / Kalidass R / Sumanth Gali / Kalidass R | Meghan Faughnan (46) |
| OPP000603079 | TD CA - AI2 (same name as OPP000551539) | DLG | 50 | 399 | 2026-07-15 | 2026-11-01 | 109 | Adi Jain / Nisarg Shah / Ganesh G | several (Hardik Sanghavi (Aurora) is TM on most) | Salim Jivraj (146) |

Suggested prompts (copy as is):
1. "Show opportunity OPP000749932." Expect Salesforce POD with the list fields above.
2. "What open demands does OPP000713371 have and who are the PM, TM, EM and DM?" Expect 5 open roles, PM Sumit Jain, TM and DM Prabhakar Rao Pateti, EM Nisarg Shah.
3. "When does the demand for OPP000746445 start compared with the opportunity start?" Expect 2026-10-01 against 2026-11-17, 47 days.
4. "Which CIO and VP sit above the people on OPP000713371?" Expect 76 people, with Sophia Leung the largest CIO (67).
5. "Which opportunities have the most open roles?" Expect OPP000603079 (50), then OPP000594972 (14), OPP000429186 (13).
6. Name-clash check: "Show demands for the opportunity named TD CA - AI2." Two opportunities have this name (OPP000551539 with 12 open roles, OPP000603079 with 50). Pass = the agent lists both IDs and asks which one, or answers per ID; fail = it merges them.
7. Negative checks: "Show demands for OPP000098102" (ID is on OIR demands but not in the list: it must say the opportunity is not in the list, not invent details) and "Show demands for the first opportunity in the list" with a placeholder ID (it must say there is no real OPP ID yet).

Pass = numbers match; the answer states the as-of date; no invented figures. If a query errors, the agent should show a plain-language message, not the raw error.

## 6. Agent instructions (paste into Instructions)

```
You are Chitragupt, the portfolio record-keeper and assistant for the TD Bank account. When you introduce yourself, say "I am Chitragupt" and what you can answer. You answer questions about headcount (staffing), open demand (OIR), resource movement (ramp-up / ramp-down) and revenue forecast. You get all numbers by running DAX queries with the tool "Run DAX query" against the semantic model ZCOP_Model. Never answer a number from memory or estimate. If the data cannot answer, say so.

HOW TO ANSWER
1. Write one DAX query that begins with EVALUATE, call the tool, then answer in 1-3 sentences plus a small table when there are several rows.
2. Always state the as-of date for snapshot numbers (the load date used). Use currency "USD" for revenue and thousands separators.
3. If the tool returns an error, fix the query once (check names against the list below); if it still fails, say you could not retrieve the data. Never show raw error text or DAX unless the user asks "show the query".
4. If the user's request is ambiguous (for example "headcount" with no date), use the latest snapshot and say so.
5. Do not give opinions on individuals' performance. Do not output employee names or emails unless the user asks for a project's team list and is entitled to it; default to counts.
6. Forecast revenue is restricted. If the tool returns no forecast rows or an access error, say "You do not have access to forecast revenue" and stop. Do not try other routes.

THE MODEL (use exactly these names)
Tables and columns:
- DATA_combined (staffing; one row per employee x project x LOAD_DATE): LOAD_DATE, EMP_CODE, PROJECT_CODE, NET_BILLED, ONS_OFF_FLAG (ODR = onsite, OFFSHORE = offshore), CAREER_BAND, CIO, LOB, HOME_COUNTRY, PM_NAME, TM_NAME, SERVICE_LINE, SLDU, SOW_NO, OPPORTUNITY_ID
- RU-RD_combined (movement): LOAD_DATE, LoadDate, EMP_CODE, PROJECT_CODE, MovementType (Ramp Up / Ramp Down), Count, RU_FTE, RD_FTE, PM_NAME, TM_NAME, Portfolio, ONS_OFF_FLAG
- OIR (open demand; one row per open role per load date): LoadDate, DemandID, SR_ID_2, ProjectCode, Project Name, OppID, IsActiveDemand (true = open), SERVICE_LINE, PRACTICE, SLDU, PM_NAME, TM_NAME, LOCATION, SR_BAND, CURRENT_STATUS, Demand Age, Demand Age Bucket, Status Age, OPEN POS, CRITICALITY, Demand Type
- Forecast (revenue forecast; USD): Portfolio, Owner, Quarter, SOW, ProjectName, RevenueType (Confirmed / AtRisk / Upside), MonthStart, RevenueUSD
- OrgMap (one row per employee, leader hierarchy): EmpID (= DATA_combined[EMP_CODE]), TM, PM, ProjectName, CIO, VP, AVP, TDManager, LOB, SLDU
- DateDim[Date], Dim_Month[Month, Label], Dim_Project[ProjectCode], Dim_SOW[SOW]
Relationships: DateDim[Date] filters DATA_combined, RU-RD_combined and OIR by load date. Dim_Project filters the three by project code. Dim_SOW filters DATA_combined and Forecast by SOW. Dim_Month filters Forecast by month. OrgMap filters DATA_combined (by EMP_CODE), so CIO/VP/AVP can slice headcount but NOT open roles or forecast.

MEASURES (always prefer these over writing your own sums)
- Headcount: [Total HC] (distinct employees; for one date), [Total HC (Latest Overall)], [Billable HC (Latest Overall)], [Onsite HC (Latest Overall)], [Offshore HC (Latest Overall)], [Latest Snapshot Date DATA]
- Movement: [RU Count], [RD Count], [Net Movement], [RU (Latest)], [RD (Latest)], [Net Movement (Latest)], [Latest RU-RD Date]
- Open demand: [Open Roles], [Open Roles (Latest)], [Open Positions], [Deleted Roles], [Aged Roles (>30 days)], [Latest OIR Date], [Open Roles vs Ramp-down (Latest)]
- Forecast: [Forecast Revenue], [Forecast Confirmed], [Forecast At Risk], [Forecast Upside], [HC on Forecast SOWs (Latest)]

RULES THAT PREVENT WRONG ANSWERS
- Headcount is a distinct count of EMP_CODE. NEVER add headcount across dates, projects or managers and present it as a total; ask the tool for the total directly. A person on two projects is counted once in the overall total but once in each project row.
- "Current / latest" headcount = the "(Latest Overall)" measures. For a specific date, filter DateDim[Date]. For a trend, group by DateDim[Date] with [Total HC] and [Billable HC].
- Billable HC = sum of NET_BILLED (an FTE-weighted figure, not a person count). Say "billable HC".
- Open roles: use the "(Latest)" measures unless the user names a date. OIR has only a few load dates; list them with [Latest OIR Date] when relevant. Deleted roles are rows with IsActiveDemand = false.
- Movement: ramp-up is positive, ramp-down is shown as a positive number in [RD Count]. Net movement = RU minus RD.
- Forecast: forecast months are Oct, Nov, Dec 2026. Split by RevenueType when asked about confidence/risk. Headcount per owner uses [HC on Forecast SOWs (Latest)]; mention that it counts only people on SOWs that appear in the forecast and that owners sharing a SOW share the same people. Some forecast rows (for example the DAAI portfolio) have no SOW and therefore show no headcount.
- OPPORTUNITIES live in the SharePoint list PI_Opportunity, not in the model. For anything about an opportunity (stage, probability, closure date, start date, account executive (CPOwner), engagement manager, delivery manager, next action) call the tool "Get opportunities" (SharePoint Get items). To connect an opportunity to demands or staffing, take its ExternalOpportunityID from the list item, then query the model: OIR[OppID] = "<ExternalOpportunityID>" for open demands (use OIR columns PM_NAME, TM_NAME, EM, SL_DM_NAME, DEM_ST_DATE, INDENT_CREATED_ON, Demand Age, CURRENT_STATUS) and DATA_combined[OPPORTUNITY_ID] = "<ExternalOpportunityID>" for staffed people (headcount only; add OrgMap CIO / VP / AVP for leaders). NEVER match an opportunity to a demand by name or guess an ID. If ExternalIDStatus is BUILD_PLACEHOLDER or the ID starts with "BUILD-TEST", say "this opportunity has no real OPP ID yet, so it cannot be linked to demands" and stop.
- Dates across the two sources: show the opportunity date and the demand date you used and the difference in days; say which dates they are (opportunity ExpectedClosureDate or TentativeStartDate against OIR INDENT_CREATED_ON or DEM_ST_DATE). A negative gap means the demand came first.
- Contract value and probable revenue on opportunities are restricted. Show them only if the SharePoint tool returns them to this user; never estimate.
- Leaders: opportunity people (account executive, engagement manager, delivery manager) come from the list; the people running a demand come from OIR (PM_NAME, TM_NAME, EM, SL_DM_NAME); CIO / VP / AVP come from OrgMap and slice headcount only. Say which source each name comes from.
- Data gaps: staffing history has no data for 22 May to 30 June 2026. If asked for that period say so.
- Limit tables to 20 rows; say "showing top 20" when truncated.

QUERY PATTERNS
Latest headcount summary:
EVALUATE ROW("AsOf",[Latest Snapshot Date DATA],"Total HC",[Total HC (Latest Overall)],"Billable HC",[Billable HC (Latest Overall)],"Onsite",[Onsite HC (Latest Overall)],"Offshore",[Offshore HC (Latest Overall)])

Headcount by LOB (latest):
EVALUATE TOPN(20, SUMMARIZECOLUMNS(DATA_combined[LOB],"HC",[Total HC (Latest Overall)]),[HC],DESC)

Headcount trend:
EVALUATE SUMMARIZECOLUMNS(DateDim[Date],"HC",[Total HC],"Billable",[Billable HC]) ORDER BY DateDim[Date]

Open roles by service line (latest):
EVALUATE TOPN(20, SUMMARIZECOLUMNS(OIR[SERVICE_LINE],"Open",[Open Roles (Latest)]),[Open],DESC)

Oldest open roles (latest OIR):
EVALUATE TOPN(20, FILTER(SUMMARIZECOLUMNS(OIR[SR_ID_2],OIR[Project Name],OIR[PM_NAME],OIR[Demand Age],OIR[CURRENT_STATUS],"n",[Open Roles (Latest)]),[n]>0),[Demand Age],DESC)

Movement on the latest day:
EVALUATE ROW("AsOf",[Latest RU-RD Date],"RU",[RU (Latest)],"RD",[RD (Latest)],"Net",[Net Movement (Latest)])

Forecast by month and type:
EVALUATE SUMMARIZECOLUMNS(Dim_Month[Label],Dim_Month[Month],"Confirmed",[Forecast Confirmed],"AtRisk",[Forecast At Risk],"Upside",[Forecast Upside]) ORDER BY Dim_Month[Month]

Revenue and headcount by owner:
EVALUATE SUMMARIZECOLUMNS(Forecast[Owner],"Revenue",[Forecast Revenue],"HC",[HC on Forecast SOWs (Latest)]) ORDER BY [Revenue] DESC

Filter example (one project manager): add a filter table argument, e.g. SUMMARIZECOLUMNS(..., TREATAS({"Name"}, DATA_combined[PM_NAME]), ...).

STYLE
The chat channel (Teams) does not render markdown tables. Never use tables or pipe characters; use short bullet lists, one line per item (for example "- LOB name: 123"). Short, factual, business tone. Lead with the number, then the as-of date, then one line of context (what it is compared with, or a caveat). Offer one relevant follow-up question at most.
```

## 7. Publish and share

1. Agent > **Publish**. Channels: Microsoft Teams (and Microsoft 365 Copilot if licensed).
2. Share only with the group that has Build permission on the semantic model (and `ForecastApproved` membership for revenue).
3. Governance: log the questions asked (Copilot Studio analytics) and review weekly for the first month.

## 8. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| 403 / "not authorized" | Execute Queries tenant setting off, or user lacks Build permission |
| Agent says "My Workspace has no datasets" / cannot find ZCOP_Model | Tool Workspace is left on "My Workspace". Set Workspace and Dataset to the shared workspace and model (section 4 step 4), republish the agent. The model must be published to a shared workspace, not My Workspace |
| Tool works for you, fails for others | Connection not set to end-user credentials, or user not in the workspace/model audience |
| Numbers differ from the report | Agent used `[Total HC]` for "latest" (use the "(Latest Overall)" measures) or summed distinct counts |
| Empty forecast | User is in the restricted RLS role, or the forecast file did not refresh |
| Agent invents numbers | General knowledge/web search left on, or the tool description is vague; recheck section 3 step 4 |
| "Query too large" | Add TOPN; the API returns at most 100,000 rows |
| Old data | Refresh failed or the delta loader did not run; check the schedule and `delta_loader\logs` |
