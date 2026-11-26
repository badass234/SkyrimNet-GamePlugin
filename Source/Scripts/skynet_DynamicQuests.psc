Scriptname skynet_DynamicQuests extends Quest
{Manages reusable dynamic quest shells (001301..001303) with runtime compass/map markers and 2+ endings per quest.}

Int Property SLOT_COUNT = 3 AutoReadOnly
String Property KEY_ACTIVE = "SkyrimNet_DQ_Active" AutoReadOnly
String Property KEY_TITLE = "SkyrimNet_DQ_Title" AutoReadOnly
String Property KEY_SUMMARY = "SkyrimNet_DQ_Summary" AutoReadOnly
String Property KEY_APPROACH = "SkyrimNet_DQ_Approach" AutoReadOnly
String Property KEY_OBJ_TEXT = "SkyrimNet_DQ_ObjText" AutoReadOnly
String Property KEY_TWIST = "SkyrimNet_DQ_Twist" AutoReadOnly

Function Maintenance()
    SeverActionsNativeExt2.Settings_Set("allowConjuredGold", "true")

    SkyrimNetApi.RegisterDecorator("dq_active_quests", "skynet_DynamicQuests", "DecoratorActiveQuests")
    SkyrimNetApi.RegisterDecorator("dq_real_entities", "skynet_DynamicQuests", "DecoratorRealEntities")
    SkyrimNetApi.RegisterDecorator("dq_nearby_locks", "skynet_DynamicQuests", "DecoratorNearbyLocks")

    String q = StringUtil.AsChar(34)
    String offerSchema = "{" + q + "title" + q + ":" + q + "string" + q + "," + q + "target_name" + q + ":" + q + "string" + q + "," + q + "objective" + q + ":" + q + "string" + q + "," + q + "summary" + q + ":" + q + "string" + q + "}"
    String branchSchema = "{" + q + "approach" + q + ":" + q + "string" + q + "," + q + "objective" + q + ":" + q + "string" + q + "," + q + "summary" + q + ":" + q + "string" + q + "}"
    String twistSchema = "{" + q + "alt_target_name" + q + ":" + q + "string" + q + "," + q + "objective" + q + ":" + q + "string" + q + "," + q + "summary" + q + ":" + q + "string" + q + "}"
    String completeSchema = "{" + q + "approach" + q + ":" + q + "string" + q + "," + q + "outcome_summary" + q + ":" + q + "string" + q + "}"
    String keySchema = "{" + q + "mode" + q + ":" + q + "string" + q + "," + q + "target_hint" + q + ":" + q + "string" + q + "}"
    String grantSchema = "{" + q + "item_name" + q + ":" + q + "string" + q + "," + q + "count" + q + ":" + q + "number" + q + "}"

    SkyrimNetApi.RegisterAction( \
        "DQ_OfferDynamicQuest", \
        "Start or update an unscripted dynamic quest bound to the current speaker with a live compass marker and 2+ endings (peaceful, bribe, intimidate, combat). If the speaker already has an active dynamic quest, this updates that same quest in place (call ONLY when new concrete details, target, or step emerge; otherwise choose None). Params: title (short logical Russian title 2-5 words about the actual subject, e.g. 'Ценный груз в порту', never generic like 'Новое дело'), target_name, objective (concrete Russian next step), summary.", \
        "skynet_DynamicQuests", "Offer_IsEligible", \
        "skynet_DynamicQuests", "Offer_Execute", \
        "", "PAPYRUS", 6, offerSchema)

    SkyrimNetApi.RegisterAction( \
        "DQ_ResolveBranch", \
        "Advance an active dynamic quest along the chosen approach (peaceful, bribe, intimidate, provoke) and move the marker back to QuestGiver or next step.", \
        "skynet_DynamicQuests", "Branch_IsEligible", \
        "skynet_DynamicQuests", "Branch_Execute", \
        "", "PAPYRUS", 7, branchSchema)

    SkyrimNetApi.RegisterAction( \
        "DQ_TriggerTwist", \
        "Introduce an unexpected mid-quest twist and retarget the compass marker to AltTarget. Params: alt_target_name, objective, summary.", \
        "skynet_DynamicQuests", "Twist_IsEligible", \
        "skynet_DynamicQuests", "Twist_Execute", \
        "", "PAPYRUS", 5, twistSchema)

    SkyrimNetApi.RegisterAction( \
        "DQ_CompleteQuest", \
        "Finish the active dynamic quest with a lasting world outcome and memory. Params: approach, outcome_summary.", \
        "skynet_DynamicQuests", "Complete_IsEligible", \
        "skynet_DynamicQuests", "Complete_Execute", \
        "", "PAPYRUS", 8, completeSchema)

    SkyrimNetApi.RegisterAction( \
        "UnlockOrGiveKey", \
        "Use when the speaker hands over a key ('на ключ', 'держи ключ') OR agrees right now to unlock/open a locked door, cellar, room or chest nearby (especially locks listed in Nearby Locked Doors/Containers whose key is not in the speaker's Inventory). Gives the real matching key to the player and unlocks the lock. Params: mode ('give_key_or_unlock' or 'unlock_only'), target_hint (Russian hint such as 'подвал', 'дверь', 'сундук', or key name).", \
        "skynet_DynamicQuests", "UnlockOrGiveKey_IsEligible", \
        "skynet_DynamicQuests", "UnlockOrGiveKey_Execute", \
        "", "PAPYRUS_CUSTOM", 9, keySchema, "items")

    SkyrimNetApi.RegisterAction( \
        "GrantPromisedItem", \
        "Use ONLY when the speaker explicitly hands over a standard task supply, consumable, drink, or tool right now (e.g. 'Отмычка', 'Факел', 'Зелье лечения', 'Зелье исцеления болезней', 'Зелье сопротивления яду', 'Мёд Хоннинга', 'Нордский мёд', 'Эль', 'Хлеб', 'Кирка', 'Колун', 'Железный кинжал') that is NOT listed in the speaker's Inventory above. If the item IS in the speaker's Inventory, use GiveItem instead. Params: item_name (Russian name), count (1..5).", \
        "skynet_DynamicQuests", "GrantPromisedItem_IsEligible", \
        "skynet_DynamicQuests", "GrantPromisedItem_Execute", \
        "", "PAPYRUS_CUSTOM", 7, grantSchema, "items")

    ; Pass 1: Restore runtime quest titles/objectives and backfill giver metadata on load
    Int i = 0
    While i < SLOT_COUNT
        Quest q = GetSlotQuest(i)
        If q && StorageUtil.GetIntValue(q, KEY_ACTIVE, 0) == 1
            String savedTitle = StorageUtil.GetStringValue(q, KEY_TITLE, "")
            If savedTitle != ""
                q.SetName(savedTitle)
            EndIf
            String savedObj = StorageUtil.GetStringValue(q, KEY_OBJ_TEXT, "")
            Int curStage = q.GetCurrentStageID()
            If savedObj != "" && curStage >= 10 && curStage < 100
                PO3_SKSEFunctions.SetObjectiveText(q, savedObj, curStage)
            EndIf
            If StorageUtil.GetFormValue(q, "SkyrimNet_DQ_Giver", None) == None
                ReferenceAlias ga = q.GetAliasById(0) as ReferenceAlias
                If ga && ga.GetReference()
                    ObjectReference gRef = ga.GetReference()
                    StorageUtil.SetFormValue(q, "SkyrimNet_DQ_Giver", gRef as Form)
                    StorageUtil.SetStringValue(q, "SkyrimNet_DQ_GiverName", gRef.GetDisplayName())
                EndIf
            EndIf
        EndIf
        i += 1
    EndWhile

    ; Pass 2: Deduplicate pre-existing duplicate slots, keeping newest/highest slot
    i = 0
    While i < SLOT_COUNT - 1
        Quest qi = GetSlotQuest(i)
        If qi && StorageUtil.GetIntValue(qi, KEY_ACTIVE, 0) == 1
            Form gi = StorageUtil.GetFormValue(qi, "SkyrimNet_DQ_Giver", None)
            String ni = StorageUtil.GetStringValue(qi, "SkyrimNet_DQ_GiverName", "")
            String ti = StorageUtil.GetStringValue(qi, KEY_TITLE, "")
            Bool isDup = False
            Int j = i + 1
            While j < SLOT_COUNT && !isDup
                Quest qj = GetSlotQuest(j)
                If qj && StorageUtil.GetIntValue(qj, KEY_ACTIVE, 0) == 1
                    Form gj = StorageUtil.GetFormValue(qj, "SkyrimNet_DQ_Giver", None)
                    String nj = StorageUtil.GetStringValue(qj, "SkyrimNet_DQ_GiverName", "")
                    String tj = StorageUtil.GetStringValue(qj, KEY_TITLE, "")
                    If (gi && gi == gj) || (ni != "" && ni == nj) || (ti != "" && ti == tj)
                        isDup = True
                    EndIf
                EndIf
                j += 1
            EndWhile
            If isDup
                qi.SetObjectiveDisplayed(10, False, False)
                qi.SetObjectiveDisplayed(20, False, False)
                qi.SetObjectiveDisplayed(25, False, False)
                qi.SetObjectiveDisplayed(30, False, False)
                qi.SetObjectiveDisplayed(31, False, False)
                qi.SetObjectiveDisplayed(32, False, False)
                qi.SetObjectiveDisplayed(33, False, False)
                qi.SetActive(False)
                qi.Stop()
                qi.Reset()
                StorageUtil.SetIntValue(qi, KEY_ACTIVE, 0)
                StorageUtil.UnsetFormValue(qi, "SkyrimNet_DQ_Giver")
                StorageUtil.UnsetStringValue(qi, "SkyrimNet_DQ_GiverName")
                StorageUtil.UnsetStringValue(qi, KEY_TITLE)
                StorageUtil.UnsetStringValue(qi, KEY_OBJ_TEXT)
                StorageUtil.UnsetStringValue(qi, KEY_SUMMARY)
                StorageUtil.UnsetStringValue(qi, KEY_APPROACH)
            EndIf
        EndIf
        i += 1
    EndWhile
EndFunction

Quest Function GetSlotQuest(Int aiSlot)
    If aiSlot == 0
        Return Game.GetFormFromFile(0x001301, "SkyrimNet.esp") as Quest
    ElseIf aiSlot == 1
        Return Game.GetFormFromFile(0x001302, "SkyrimNet.esp") as Quest
    ElseIf aiSlot == 2
        Return Game.GetFormFromFile(0x001303, "SkyrimNet.esp") as Quest
    EndIf
    Return None
EndFunction

Int Function FindFreeSlot()
    Int i = 0
    While i < SLOT_COUNT
        Quest q = GetSlotQuest(i)
        If q && StorageUtil.GetIntValue(q, KEY_ACTIVE, 0) == 0 && !q.IsRunning()
            Return i
        EndIf
        i += 1
    EndWhile
    Return -1
EndFunction

Int Function FindSlotForActor(Actor akActor)
    If !akActor
        Return -1
    EndIf
    String actorName = akActor.GetDisplayName()
    Int i = 0
    While i < SLOT_COUNT
        Quest q = GetSlotQuest(i)
        If q && StorageUtil.GetIntValue(q, KEY_ACTIVE, 0) == 1
            Form savedGiver = StorageUtil.GetFormValue(q, "SkyrimNet_DQ_Giver", None)
            If savedGiver && savedGiver == (akActor as Form)
                Return i
            EndIf
            ReferenceAlias giver = q.GetAliasById(0) as ReferenceAlias
            ReferenceAlias target = q.GetAliasById(1) as ReferenceAlias
            ReferenceAlias alt = q.GetAliasById(2) as ReferenceAlias
            If (giver && giver.GetReference() == akActor) || (target && target.GetReference() == akActor) || (alt && alt.GetReference() == akActor)
                Return i
            EndIf
            String savedGiverName = StorageUtil.GetStringValue(q, "SkyrimNet_DQ_GiverName", "")
            If actorName != "" && savedGiverName != "" && savedGiverName == actorName
                Return i
            EndIf
        EndIf
        i += 1
    EndWhile
    Return -1
EndFunction

Bool Function HasActiveSlot()
    Int i = 0
    While i < SLOT_COUNT
        Quest q = GetSlotQuest(i)
        If q && StorageUtil.GetIntValue(q, KEY_ACTIVE, 0) == 1
            Return True
        EndIf
        i += 1
    EndWhile
    Return False
EndFunction

String Function GetSlotTitleForActor(Actor akActor)
    Int slot = FindSlotForActor(akActor)
    If slot < 0
        Return ""
    EndIf
    Quest q = GetSlotQuest(slot)
    If !q
        Return ""
    EndIf
    Return StorageUtil.GetStringValue(q, KEY_TITLE, q.GetName())
EndFunction

Int Function StartDynamicContract(Actor akGiver, Actor akTarget, String asTitle, String asObjective, String asSummary)
    Int existingSlot = -1
    If akGiver
        String giverName = akGiver.GetDisplayName()
        Int i = 0
        While i < SLOT_COUNT && existingSlot < 0
            Quest cand = GetSlotQuest(i)
            If cand && StorageUtil.GetIntValue(cand, KEY_ACTIVE, 0) == 1
                Form cg = StorageUtil.GetFormValue(cand, "SkyrimNet_DQ_Giver", None)
                ReferenceAlias cga = cand.GetAliasById(0) as ReferenceAlias
                String cgn = StorageUtil.GetStringValue(cand, "SkyrimNet_DQ_GiverName", "")
                String ct = StorageUtil.GetStringValue(cand, KEY_TITLE, "")
                If (cg && cg == (akGiver as Form)) || (cga && cga.GetReference() == akGiver) || (giverName != "" && cgn == giverName) || (!cg && asTitle != "" && ct == asTitle)
                    existingSlot = i
                EndIf
            EndIf
            i += 1
        EndWhile
    EndIf

    If existingSlot >= 0
        Quest q = GetSlotQuest(existingSlot)
        If !q
            Return -1
        EndIf
        String prevTitle = StorageUtil.GetStringValue(q, KEY_TITLE, "")
        String finalTitle = prevTitle
        If asTitle != "" && asTitle != "Неожиданное дело"
            finalTitle = asTitle
        ElseIf finalTitle == ""
            finalTitle = asTitle
        EndIf
        If !q.IsRunning()
            q.Start()
        EndIf
        q.SetActive(True)
        If finalTitle != ""
            q.SetName(finalTitle)
            StorageUtil.SetStringValue(q, KEY_TITLE, finalTitle)
        EndIf
        If akGiver
            ReferenceAlias giverAlias = q.GetAliasById(0) as ReferenceAlias
            If giverAlias
                giverAlias.ForceRefTo(akGiver)
            EndIf
            StorageUtil.SetFormValue(q, "SkyrimNet_DQ_Giver", akGiver as Form)
            StorageUtil.SetStringValue(q, "SkyrimNet_DQ_GiverName", akGiver.GetDisplayName())
        EndIf
        If akTarget
            ReferenceAlias targetAlias = q.GetAliasById(1) as ReferenceAlias
            If targetAlias
                targetAlias.ForceRefTo(akTarget)
            EndIf
        EndIf
        String prevObj = StorageUtil.GetStringValue(q, KEY_OBJ_TEXT, "")
        String objText = asObjective
        If objText == ""
            objText = prevObj
        EndIf
        If objText == ""
            objText = finalTitle
        EndIf
        Int curStage = q.GetCurrentStageID()
        If curStage < 10 || curStage >= 100
            q.SetStage(10)
            curStage = 10
        EndIf
        If objText != prevObj && curStage == 10
            q.SetObjectiveCompleted(10, True)
            q.SetStage(20)
            PO3_SKSEFunctions.SetObjectiveText(q, objText, 20)
            q.SetObjectiveDisplayed(20, True, True)
        Else
            q.SetObjectiveDisplayed(curStage, False, False)
            PO3_SKSEFunctions.SetObjectiveText(q, objText, curStage)
            q.SetObjectiveDisplayed(curStage, True, True)
        EndIf
        StorageUtil.SetStringValue(q, KEY_OBJ_TEXT, objText)
        If asSummary != ""
            StorageUtil.SetStringValue(q, KEY_SUMMARY, asSummary)
        EndIf
        If finalTitle != ""
            Debug.Notification("Задание обновлено: " + finalTitle)
        EndIf
        Return existingSlot
    EndIf

    Int slot = FindFreeSlot()
    If slot < 0
        Return -1
    EndIf
    Quest q = GetSlotQuest(slot)
    If !q
        Return -1
    EndIf

    q.Reset()
    If asTitle != ""
        q.SetName(asTitle)
    EndIf
    q.Start()
    If asTitle != ""
        q.SetName(asTitle)
    EndIf
    If akGiver
        ReferenceAlias giverAlias = q.GetAliasById(0) as ReferenceAlias
        If giverAlias
            giverAlias.ForceRefTo(akGiver)
        EndIf
    EndIf
    If akTarget
        ReferenceAlias targetAlias = q.GetAliasById(1) as ReferenceAlias
        If targetAlias
            targetAlias.ForceRefTo(akTarget)
        EndIf
    EndIf
    q.SetActive(True)
    q.SetStage(10)

    String objText = asObjective
    If objText == ""
        objText = asTitle
    EndIf
    PO3_SKSEFunctions.SetObjectiveText(q, objText, 10)
    q.SetObjectiveDisplayed(10, True, True)

    StorageUtil.SetIntValue(q, KEY_ACTIVE, 1)
    StorageUtil.SetStringValue(q, KEY_TITLE, asTitle)
    StorageUtil.SetStringValue(q, KEY_SUMMARY, asSummary)
    StorageUtil.SetStringValue(q, KEY_APPROACH, "")
    StorageUtil.SetStringValue(q, KEY_OBJ_TEXT, objText)
    StorageUtil.SetIntValue(q, KEY_TWIST, 0)
    If akGiver
        StorageUtil.SetFormValue(q, "SkyrimNet_DQ_Giver", akGiver as Form)
        StorageUtil.SetStringValue(q, "SkyrimNet_DQ_GiverName", akGiver.GetDisplayName())
    EndIf

    If asTitle != ""
        Debug.Notification("Новое задание: " + asTitle)
    EndIf
    Return slot
EndFunction

Function AdvanceBranch(Int aiSlot, String asApproach, String asObjective, String asSummary)
    Quest q = GetSlotQuest(aiSlot)
    If !q || StorageUtil.GetIntValue(q, KEY_ACTIVE, 0) != 1
        Return
    EndIf

    q.SetObjectiveCompleted(10, True)
    q.SetObjectiveCompleted(20, True)
    q.SetObjectiveCompleted(25, True)

    Int nextStage = 30
    If asApproach == "bribe"
        nextStage = 31
    ElseIf asApproach == "intimidate"
        nextStage = 32
    ElseIf asApproach == "provoke"
        nextStage = 33
    EndIf

    q.SetStage(nextStage)
    If asObjective != ""
        PO3_SKSEFunctions.SetObjectiveText(q, asObjective, nextStage)
        StorageUtil.SetStringValue(q, KEY_OBJ_TEXT, asObjective)
    EndIf
    q.SetObjectiveDisplayed(nextStage, True, True)
    q.SetActive(True)

    StorageUtil.SetStringValue(q, KEY_APPROACH, asApproach)
    If asSummary != ""
        StorageUtil.SetStringValue(q, KEY_SUMMARY, asSummary)
    EndIf
EndFunction

Function TriggerTwist(Int aiSlot, Actor akAltTarget, String asObjective, String asSummary)
    Quest q = GetSlotQuest(aiSlot)
    If !q || StorageUtil.GetIntValue(q, KEY_ACTIVE, 0) != 1
        Return
    EndIf
    If akAltTarget
        ReferenceAlias altAlias = q.GetAliasById(2) as ReferenceAlias
        If altAlias
            altAlias.ForceRefTo(akAltTarget)
        EndIf
    EndIf
    q.SetObjectiveCompleted(10, True)
    q.SetObjectiveCompleted(20, True)
    q.SetStage(25)
    If asObjective != ""
        PO3_SKSEFunctions.SetObjectiveText(q, asObjective, 25)
        StorageUtil.SetStringValue(q, KEY_OBJ_TEXT, asObjective)
    EndIf
    q.SetObjectiveDisplayed(25, True, True)
    q.SetActive(True)
    StorageUtil.SetIntValue(q, KEY_TWIST, 1)
    If asSummary != ""
        StorageUtil.SetStringValue(q, KEY_SUMMARY, asSummary)
    EndIf
    Debug.Notification("Поворот сюжета: " + asObjective)
EndFunction

Function CompleteSlot(Int aiSlot, String asApproach, String asOutcomeSummary)
    Quest q = GetSlotQuest(aiSlot)
    If !q
        Return
    EndIf
    Int endStage = 100
    If asApproach == "bribe"
        endStage = 101
    ElseIf asApproach == "intimidate"
        endStage = 102
    ElseIf asApproach == "provoke"
        endStage = 103
    EndIf

    String title = StorageUtil.GetStringValue(q, KEY_TITLE, q.GetName())
    q.SetStage(endStage)
    q.SetStage(200)
    q.CompleteAllObjectives()
    q.CompleteQuest()
    q.Stop()

    StorageUtil.SetIntValue(q, KEY_ACTIVE, 0)
    StorageUtil.UnsetFormValue(q, "SkyrimNet_DQ_Giver")
    StorageUtil.UnsetStringValue(q, "SkyrimNet_DQ_GiverName")
    StorageUtil.UnsetStringValue(q, KEY_TITLE)
    StorageUtil.UnsetStringValue(q, KEY_OBJ_TEXT)
    StorageUtil.UnsetStringValue(q, KEY_SUMMARY)
    StorageUtil.UnsetStringValue(q, KEY_APPROACH)
    If asOutcomeSummary != ""
        SkyrimNetApi.AddWorldKnowledge(title + " (" + asApproach + "): " + asOutcomeSummary, "", False, 0.7, title)
        SkyrimNetApi.RegisterPersistentEvent("Динамический квест «" + title + "» завершён (" + asApproach + "): " + asOutcomeSummary, Game.GetPlayer(), None)
    EndIf
    Debug.Notification("Задание завершено: " + title)
EndFunction

String Function DecoratorActiveQuests(Actor akActor) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq
        Return ""
    EndIf
    String out = ""
    Int i = 0
    While i < dq.SLOT_COUNT
        Quest q = dq.GetSlotQuest(i)
        If q && StorageUtil.GetIntValue(q, dq.KEY_ACTIVE, 0) == 1
            String t = StorageUtil.GetStringValue(q, dq.KEY_TITLE, "")
            String o = StorageUtil.GetStringValue(q, dq.KEY_OBJ_TEXT, "")
            String ap = StorageUtil.GetStringValue(q, dq.KEY_APPROACH, "")
            String gname = StorageUtil.GetStringValue(q, "SkyrimNet_DQ_GiverName", "")
            If gname == ""
                ReferenceAlias ga = q.GetAliasById(0) as ReferenceAlias
                If ga && ga.GetReference()
                    gname = ga.GetReference().GetDisplayName()
                EndIf
            EndIf
            out += "[Slot " + (i + 1) + "] " + t
            If gname != ""
                out += " | Заказчик: " + gname
            EndIf
            out += " | Objective: " + o
            If ap != ""
                out += " | Approach: " + ap
            EndIf
            out += StringUtil.AsChar(10)
        EndIf
        i += 1
    EndWhile
    Return out
EndFunction

String Function DecoratorRealEntities(Actor akActor) Global
    Actor player = Game.GetPlayer()
    Actor[] loaded = PO3_SKSEFunctions.GetActorsByProcessingLevel(0)
    If !loaded || loaded.Length == 0
        Return ""
    EndIf
    String out = ""
    Int count = 0
    Int i = 0
    While i < loaded.Length && count < 12
        Actor a = loaded[i]
        If a && a != player && a != akActor && !a.IsDead()
            String dname = a.GetDisplayName()
            If dname != ""
                If out != ""
                    out += ", "
                EndIf
                out += dname
                count += 1
            EndIf
        EndIf
        i += 1
    EndWhile
    Return out
EndFunction

Actor Function FindBestLoadedFallbackActor(Actor akExclude) Global
    Actor player = Game.GetPlayer()
    Actor[] loaded = PO3_SKSEFunctions.GetActorsByProcessingLevel(0)
    If !loaded || loaded.Length == 0
        Return None
    EndIf
    Actor best = None
    Float bestDist = 4000.0
    Int i = 0
    While i < loaded.Length
        Actor a = loaded[i]
        If a && a != player && a != akExclude && !a.IsDead() && a.GetDisplayName() != ""
            Float dist = player.GetDistance(a)
            If dist < bestDist
                bestDist = dist
                best = a
            EndIf
        EndIf
        i += 1
    EndWhile
    Return best
EndFunction

Bool Function IsNonPersonTarget(String asName) Global
    If asName == ""
        Return True
    EndIf
    If SeverActionsNative.StringContains(asName, "скивер") || SeverActionsNative.StringContains(asName, "крыс") || SeverActionsNative.StringContains(asName, "злокрыс") || \
       SeverActionsNative.StringContains(asName, "волк") || SeverActionsNative.StringContains(asName, "медвед") || SeverActionsNative.StringContains(asName, "паук") || \
       SeverActionsNative.StringContains(asName, "корус") || SeverActionsNative.StringContains(asName, "тролл") || SeverActionsNative.StringContains(asName, "драугр") || \
       SeverActionsNative.StringContains(asName, "скелет") || SeverActionsNative.StringContains(asName, "нежит") || SeverActionsNative.StringContains(asName, "призрак") || \
       SeverActionsNative.StringContains(asName, "вампир") || SeverActionsNative.StringContains(asName, "оборотен") || SeverActionsNative.StringContains(asName, "оборотн") || \
       SeverActionsNative.StringContains(asName, "великан") || SeverActionsNative.StringContains(asName, "саблезуб") || SeverActionsNative.StringContains(asName, "грязекраб") || \
       SeverActionsNative.StringContains(asName, "вороже") || SeverActionsNative.StringContains(asName, "спригган") || SeverActionsNative.StringContains(asName, "атронах") || \
       SeverActionsNative.StringContains(asName, "дракон") || SeverActionsNative.StringContains(asName, "фалмер") || SeverActionsNative.StringContains(asName, "двемер") || \
       SeverActionsNative.StringContains(asName, "центурион") || SeverActionsNative.StringContains(asName, "некромант") || SeverActionsNative.StringContains(asName, "колдун") || \
       SeverActionsNative.StringContains(asName, "бандит") || SeverActionsNative.StringContains(asName, "разбойник") || SeverActionsNative.StringContains(asName, "мародер") || \
       SeverActionsNative.StringContains(asName, "вор") || SeverActionsNative.StringContains(asName, "изго") || SeverActionsNative.StringContains(asName, "талмор") || \
       SeverActionsNative.StringContains(asName, "культист") || SeverActionsNative.StringContains(asName, "наемник") || SeverActionsNative.StringContains(asName, "страж")
        Return True
    EndIf
    If SeverActionsNative.StringContains(asName, "подвал") || SeverActionsNative.StringContains(asName, "погреб") || SeverActionsNative.StringContains(asName, "варниц") || \
       SeverActionsNative.StringContains(asName, "пещер") || SeverActionsNative.StringContains(asName, "шахт") || SeverActionsNative.StringContains(asName, "руин") || \
       SeverActionsNative.StringContains(asName, "форт") || SeverActionsNative.StringContains(asName, "лагер") || SeverActionsNative.StringContains(asName, "башн") || \
       SeverActionsNative.StringContains(asName, "гробниц") || SeverActionsNative.StringContains(asName, "курган") || SeverActionsNative.StringContains(asName, "логово") || \
       SeverActionsNative.StringContains(asName, "сундук") || SeverActionsNative.StringContains(asName, "двер") || \
       SeverActionsNative.StringContains(asName, "skeever") || SeverActionsNative.StringContains(asName, "rat") || SeverActionsNative.StringContains(asName, "bandit") || \
       SeverActionsNative.StringContains(asName, "cellar") || SeverActionsNative.StringContains(asName, "basement")
        Return True
    EndIf
    Return False
EndFunction

String Function _FormatLockEntry(ObjectReference akRef, String asFallbackLabel, Bool abCheckDoorDest) Global
    If !akRef || akRef.IsDisabled() || !akRef.IsLocked()
        Return ""
    EndIf
    String dname = akRef.GetDisplayName()
    If dname == ""
        dname = asFallbackLabel
    EndIf
    If abCheckDoorDest
        ObjectReference dest = PO3_SKSEFunctions.GetDoorDestination(akRef)
        If dest
            Cell destCell = dest.GetParentCell()
            If destCell
                String cname = destCell.GetName()
                If cname != "" && cname != dname
                    dname += " (ведёт в: " + cname + ")"
                EndIf
            EndIf
        EndIf
    EndIf
    Key reqKey = akRef.GetKey()
    If reqKey
        dname += " — требуется ключ: «" + reqKey.GetName() + "»"
    ElseIf akRef.GetLockLevel() >= 250
        dname += " — заперто на ключ"
    Else
        dname += " — заперто на замок"
    EndIf
    Return "- " + dname
EndFunction

String Function DecoratorNearbyLocks(Actor akActor) Global
    If !akActor || akActor.IsDead()
        Return ""
    EndIf
    String out = ""
    Int count = 0
    String nl = StringUtil.AsChar(10)

    ObjectReference[] doors = PO3_SKSEFunctions.FindAllReferencesOfFormType(akActor, 29, 3500.0)
    Int i = 0
    While doors && i < doors.Length && count < 6
        String entry = _FormatLockEntry(doors[i], "Дверь", True)
        If entry != ""
            If out != ""
                out += nl
            EndIf
            out += entry
            count += 1
        EndIf
        i += 1
    EndWhile

    ObjectReference[] conts = PO3_SKSEFunctions.FindAllReferencesOfFormType(akActor, 28, 1800.0)
    i = 0
    While conts && i < conts.Length && count < 6
        String entry = _FormatLockEntry(conts[i], "Сундук", False)
        If entry != ""
            If out != ""
                out += nl
            EndIf
            out += entry
            count += 1
        EndIf
        i += 1
    EndWhile
    Return out
EndFunction

Bool Function _HasLockedNearbyRef(ObjectReference[] akRefs) Global
    If !akRefs
        Return False
    EndIf
    Int i = 0
    While i < akRefs.Length
        ObjectReference r = akRefs[i]
        If r && !r.IsDisabled() && r.IsLocked()
            Return True
        EndIf
        i += 1
    EndWhile
    Return False
EndFunction

Float Function _ScoreLockedRef(Actor akActor, ObjectReference akRef, String asHint, Bool abIsDoor) Global
    If !akRef || akRef.IsDisabled() || !akRef.IsLocked()
        Return -99999.0
    EndIf
    Bool wantContainer = (asHint != "" && ( \
        SeverActionsNative.StringContains(asHint, "сундук") || \
        SeverActionsNative.StringContains(asHint, "сейф") || \
        SeverActionsNative.StringContains(asHint, "ящик") || \
        SeverActionsNative.StringContains(asHint, "шкатулк") || \
        SeverActionsNative.StringContains(asHint, "витрин")))
    Float score = 70.0
    If abIsDoor
        If wantContainer
            score = 60.0
        Else
            score = 100.0
        EndIf
    ElseIf wantContainer
        score = 110.0
    EndIf

    Key rk = akRef.GetKey()
    If rk
        score += 40.0
    EndIf
    If asHint != ""
        If SeverActionsNative.StringContains(akRef.GetDisplayName(), asHint)
            score += 80.0
        EndIf
        If rk && SeverActionsNative.StringContains(rk.GetName(), asHint)
            score += 100.0
        EndIf
        If abIsDoor
            ObjectReference dest = PO3_SKSEFunctions.GetDoorDestination(akRef)
            If dest
                Cell dc = dest.GetParentCell()
                If dc && SeverActionsNative.StringContains(dc.GetName(), asHint)
                    score += 90.0
                EndIf
            EndIf
            If PO3_SKSEFunctions.IsLoadDoor(akRef) && ( \
                SeverActionsNative.StringContains(asHint, "подвал") || \
                SeverActionsNative.StringContains(asHint, "погреб") || \
                SeverActionsNative.StringContains(asHint, "варниц"))
                score += 60.0
            EndIf
        EndIf
    EndIf
    score -= akActor.GetDistance(akRef) * 0.01
    Return score
EndFunction

Bool Function UnlockOrGiveKey_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    If !akActor || akActor == Game.GetPlayer() || akActor.IsDead() || akActor.IsInCombat() || akActor.IsHostileToActor(Game.GetPlayer())
        Return False
    EndIf
    If _HasLockedNearbyRef(PO3_SKSEFunctions.FindAllReferencesOfFormType(akActor, 29, 3500.0))
        Return True
    EndIf
    If _HasLockedNearbyRef(PO3_SKSEFunctions.FindAllReferencesOfFormType(akActor, 28, 1800.0))
        Return True
    EndIf
    Return SeverActionsNative.ActorHasItemByName(akActor, "Ключ")
EndFunction

Function UnlockOrGiveKey_Execute(Actor akActor, String contextJson, String paramsJson) Global
    Actor player = Game.GetPlayer()
    If !akActor || !player || akActor.IsDead() || akActor.IsInCombat() || akActor.IsHostileToActor(player)
        Return
    EndIf
    String mode = SkyrimNetApi.GetJsonString(paramsJson, "mode", "give_key_or_unlock")
    String hint = SeverActionsNative.TrimString(SkyrimNetApi.GetJsonString(paramsJson, "target_hint", ""))

    ObjectReference bestRef = None
    Float bestScore = -9999.0

    ObjectReference[] doors = PO3_SKSEFunctions.FindAllReferencesOfFormType(akActor, 29, 3500.0)
    Int i = 0
    While doors && i < doors.Length
        Float sc = _ScoreLockedRef(akActor, doors[i], hint, True)
        If sc > bestScore
            bestScore = sc
            bestRef = doors[i]
        EndIf
        i += 1
    EndWhile

    ObjectReference[] conts = PO3_SKSEFunctions.FindAllReferencesOfFormType(akActor, 28, 1800.0)
    i = 0
    While conts && i < conts.Length
        Float sc = _ScoreLockedRef(akActor, conts[i], hint, False)
        If sc > bestScore
            bestScore = sc
            bestRef = conts[i]
        EndIf
        i += 1
    EndWhile

    Debug.SendAnimationEvent(akActor, "IdleGive")

    If bestRef
        Key reqKey = bestRef.GetKey()
        Bool gaveKey = False
        If reqKey && mode != "unlock_only"
            If akActor.GetItemCount(reqKey) > 0
                akActor.RemoveItem(reqKey, 1, False, player)
            ElseIf player.GetItemCount(reqKey) == 0
                player.AddItem(reqKey, 1, False)
            EndIf
            gaveKey = True
        EndIf
        bestRef.Lock(False)
        If PO3_SKSEFunctions.IsLoadDoor(bestRef)
            ObjectReference destDoor = PO3_SKSEFunctions.GetDoorDestination(bestRef)
            If destDoor && destDoor.IsLocked()
                destDoor.Lock(False)
            EndIf
        EndIf

        If gaveKey && reqKey
            SkyrimNetApi.RegisterEvent("item_given", akActor.GetDisplayName() + " передал(а) «" + reqKey.GetName() + "» и открыл(а) доступ для " + player.GetDisplayName(), akActor, player)
        Else
            String lockLabel = bestRef.GetDisplayName()
            If lockLabel == ""
                lockLabel = "запертую дверь"
            EndIf
            Debug.Notification(akActor.GetDisplayName() + " отпирает: " + lockLabel)
            SkyrimNetApi.RegisterEvent("door_unlocked", akActor.GetDisplayName() + " отпер(ла) «" + lockLabel + "» для " + player.GetDisplayName(), akActor, player)
        EndIf
        Return
    EndIf

    Form heldKey = SeverActionsNative.FindItemByName(akActor, "Ключ")
    If heldKey && akActor.GetItemCount(heldKey) > 0
        akActor.RemoveItem(heldKey, 1, False, player)
        SkyrimNetApi.RegisterEvent("item_given", akActor.GetDisplayName() + " передал(а) «" + heldKey.GetName() + "» " + player.GetDisplayName(), akActor, player)
    EndIf
EndFunction

Form Function ResolveStandardSupplyForm(String asItemName) Global
    If asItemName == ""
        Return None
    EndIf
    Form found = SeverActionsNative.FindPotion(asItemName) as Form
    If found
        Return found
    EndIf
    found = SeverActionsNative.FindCookingRecipe(asItemName)
    If found
        Return found
    EndIf

    Int formId = 0
    If SeverActionsNative.StringContains(asItemName, "отмыч") || SeverActionsNative.StringContains(asItemName, "lockpick")
        formId = 0x0000000A
    ElseIf SeverActionsNative.StringContains(asItemName, "факел") || SeverActionsNative.StringContains(asItemName, "torch")
        formId = 0x0001D4EC
    ElseIf SeverActionsNative.StringContains(asItemName, "болезн") || SeverActionsNative.StringContains(asItemName, "исцелен")
        formId = 0x000AE723
    ElseIf SeverActionsNative.StringContains(asItemName, "противояд") || SeverActionsNative.StringContains(asItemName, "яд") || SeverActionsNative.StringContains(asItemName, "poison")
        formId = 0x00065A64
    ElseIf SeverActionsNative.StringContains(asItemName, "лечен") || SeverActionsNative.StringContains(asItemName, "лечебн") || SeverActionsNative.StringContains(asItemName, "целебн") || SeverActionsNative.StringContains(asItemName, "health")
        formId = 0x0003EADD
    ElseIf SeverActionsNative.StringContains(asItemName, "магии") || SeverActionsNative.StringContains(asItemName, "ман") || SeverActionsNative.StringContains(asItemName, "magicka")
        formId = 0x0003EAE0
    ElseIf SeverActionsNative.StringContains(asItemName, "запас") || SeverActionsNative.StringContains(asItemName, "вынослив") || SeverActionsNative.StringContains(asItemName, "stamina")
        formId = 0x0003EAE5
    ElseIf SeverActionsNative.StringContains(asItemName, "хоннинг")
        formId = 0x000508CA
    ElseIf SeverActionsNative.StringContains(asItemName, "черно-вереск") || SeverActionsNative.StringContains(asItemName, "черновереск")
        formId = 0x0002C35A
    ElseIf SeverActionsNative.StringContains(asItemName, "мед") || SeverActionsNative.StringContains(asItemName, "мёд") || SeverActionsNative.StringContains(asItemName, "mead")
        formId = 0x00034C5D
    ElseIf SeverActionsNative.StringContains(asItemName, "эль") || SeverActionsNative.StringContains(asItemName, "ale")
        formId = 0x00034C5E
    ElseIf SeverActionsNative.StringContains(asItemName, "вин") || SeverActionsNative.StringContains(asItemName, "wine")
        formId = 0x0003133C
    ElseIf SeverActionsNative.StringContains(asItemName, "хлеб") || SeverActionsNative.StringContains(asItemName, "bread")
        formId = 0x00065C97
    ElseIf SeverActionsNative.StringContains(asItemName, "сыр") || SeverActionsNative.StringContains(asItemName, "cheese")
        formId = 0x00064B33
    ElseIf SeverActionsNative.StringContains(asItemName, "оленин") || SeverActionsNative.StringContains(asItemName, "venison")
        formId = 0x000722BD
    ElseIf SeverActionsNative.StringContains(asItemName, "мяс") || SeverActionsNative.StringContains(asItemName, "говяд") || SeverActionsNative.StringContains(asItemName, "beef")
        formId = 0x000721E8
    ElseIf SeverActionsNative.StringContains(asItemName, "кирк") || SeverActionsNative.StringContains(asItemName, "pickaxe")
        formId = 0x000E3C16
    ElseIf SeverActionsNative.StringContains(asItemName, "колун") || SeverActionsNative.StringContains(asItemName, "дровосек") || SeverActionsNative.StringContains(asItemName, "топор")
        formId = 0x0002F2F4
    ElseIf SeverActionsNative.StringContains(asItemName, "кинжал") || SeverActionsNative.StringContains(asItemName, "dagger")
        formId = 0x0001397E
    ElseIf SeverActionsNative.StringContains(asItemName, "соль") || SeverActionsNative.StringContains(asItemName, "salt")
        formId = 0x00034CDF
    EndIf

    If formId != 0
        Return Game.GetFormFromFile(formId, "Skyrim.esm")
    EndIf
    Return None
EndFunction

Bool Function GrantPromisedItem_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    Return akActor && akActor != Game.GetPlayer() && !akActor.IsDead() && !akActor.IsInCombat() && !akActor.IsHostileToActor(Game.GetPlayer())
EndFunction

Function GrantPromisedItem_Execute(Actor akActor, String contextJson, String paramsJson) Global
    Actor player = Game.GetPlayer()
    If !akActor || !player || akActor.IsDead() || akActor.IsInCombat() || akActor.IsHostileToActor(player)
        Return
    EndIf
    String itemName = SeverActionsNative.TrimString(SkyrimNetApi.GetJsonString(paramsJson, "item_name", ""))
    If itemName == ""
        Return
    EndIf
    Int count = SkyrimNetApi.GetJsonInt(paramsJson, "count", 1)
    If count < 1
        count = 1
    ElseIf count > 5
        count = 5
    EndIf

    Form existing = SeverActionsNative.FindItemByName(akActor, itemName)
    If existing && akActor.GetItemCount(existing) > 0
        Int avail = akActor.GetItemCount(existing)
        Int transferCnt = count
        If transferCnt > avail
            transferCnt = avail
        EndIf
        Debug.SendAnimationEvent(akActor, "IdleGive")
        akActor.RemoveItem(existing, transferCnt, False, player)
        SkyrimNetApi.RegisterEvent("item_given", akActor.GetDisplayName() + " передал(а) «" + existing.GetName() + "» (x" + transferCnt + ") " + player.GetDisplayName(), akActor, player)
        Return
    EndIf

    Form resolved = ResolveStandardSupplyForm(itemName)
    If resolved
        Debug.SendAnimationEvent(akActor, "IdleGive")
        player.AddItem(resolved, count, False)
        SkyrimNetApi.RegisterEvent("item_given", akActor.GetDisplayName() + " передал(а) «" + resolved.GetName() + "» (x" + count + ") " + player.GetDisplayName(), akActor, player)
    Else
        SkyrimNetApi.RegisterEvent("item_give_failed", akActor.GetDisplayName() + " не имеет предмета «" + itemName + "» для передачи", akActor, player)
    EndIf
EndFunction

Bool Function Offer_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq || !akActor || akActor == Game.GetPlayer() || akActor.IsDead()
        Return False
    EndIf
    If dq.FindSlotForActor(akActor) >= 0
        Return True
    EndIf
    Return dq.FindFreeSlot() >= 0
EndFunction

Function Offer_Execute(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq
        Return
    EndIf
    String title = SkyrimNetApi.GetJsonString(paramsJson, "title", "Неожиданное дело")
    String targetName = SkyrimNetApi.GetJsonString(paramsJson, "target_name", "")
    String objective = SkyrimNetApi.GetJsonString(paramsJson, "objective", title)
    String summary = SkyrimNetApi.GetJsonString(paramsJson, "summary", "")

    Actor player = Game.GetPlayer()
    Actor target = None
    If targetName != ""
        Actor found = SkyrimNetApi.FindActorByName(targetName)
        If found && found != player && !found.IsDead()
            target = found
        EndIf
    EndIf

    If !target
        If targetName == "" || SeverActionsNative.StringContains(akActor.GetDisplayName(), targetName) || IsNonPersonTarget(targetName)
            target = akActor
        Else
            target = FindBestLoadedFallbackActor(akActor)
            If !target
                Debug.Trace("[SkyrimNet_DynamicQuests] Offer_Execute refused: no verified target for '" + targetName + "'")
                Debug.Notification("Задание отменено: персонаж '" + targetName + "' не найден в мире")
                Return
            EndIf
            String realName = target.GetDisplayName()
            objective = "Связаться с " + realName + " (" + title + ")"
            summary = "Поправка цели: " + realName + " вместо несуществующего '" + targetName + "'"
            SkyrimNetApi.RegisterPersistentEvent("Коррекция цели квеста: вместо «" + targetName + "» выбран реальный персонаж " + realName + ".", akActor, target)
        EndIf
    EndIf

    dq.StartDynamicContract(akActor, target, title, objective, summary)
EndFunction

Bool Function Branch_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq || !akActor
        Return False
    EndIf
    Return dq.HasActiveSlot()
EndFunction

Function Branch_Execute(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq
        Return
    EndIf
    Int slot = dq.FindSlotForActor(akActor)
    If slot < 0
        slot = 0
    EndIf
    String approach = SkyrimNetApi.GetJsonString(paramsJson, "approach", "peaceful")
    String objective = SkyrimNetApi.GetJsonString(paramsJson, "objective", "")
    String summary = SkyrimNetApi.GetJsonString(paramsJson, "summary", "")
    dq.AdvanceBranch(slot, approach, objective, summary)
EndFunction

Bool Function Twist_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq || !akActor
        Return False
    EndIf
    Return dq.HasActiveSlot()
EndFunction

Function Twist_Execute(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq
        Return
    EndIf
    Int slot = dq.FindSlotForActor(akActor)
    If slot < 0
        slot = 0
    EndIf
    String altName = SkyrimNetApi.GetJsonString(paramsJson, "alt_target_name", "")
    String objective = SkyrimNetApi.GetJsonString(paramsJson, "objective", "Проверить новую зацепку")
    String summary = SkyrimNetApi.GetJsonString(paramsJson, "summary", "")

    Actor player = Game.GetPlayer()
    Actor altActor = None
    If altName != ""
        Actor found = SkyrimNetApi.FindActorByName(altName)
        If found && found != player && !found.IsDead()
            altActor = found
        EndIf
    EndIf

    If !altActor
        altActor = FindBestLoadedFallbackActor(akActor)
        If !altActor
            Debug.Trace("[SkyrimNet_DynamicQuests] Twist_Execute refused: no verified alt target for '" + altName + "'")
            Return
        EndIf
        String realAlt = altActor.GetDisplayName()
        objective = "Проверить зацепку: " + realAlt
        summary = "Поправка поворота: " + realAlt + " вместо '" + altName + "'"
        SkyrimNetApi.RegisterPersistentEvent("Коррекция поворота сюжета: вместо «" + altName + "» выбран реальный персонаж " + realAlt + ".", akActor, altActor)
    EndIf

    dq.TriggerTwist(slot, altActor, objective, summary)
EndFunction

Bool Function Complete_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq || !akActor
        Return False
    EndIf
    Return dq.HasActiveSlot()
EndFunction

Function Complete_Execute(Actor akActor, String contextJson, String paramsJson) Global
    skynet_DynamicQuests dq = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_DynamicQuests
    If !dq
        Return
    EndIf
    Int slot = dq.FindSlotForActor(akActor)
    If slot < 0
        slot = 0
    EndIf
    String approach = SkyrimNetApi.GetJsonString(paramsJson, "approach", "peaceful")
    String outcome = SkyrimNetApi.GetJsonString(paramsJson, "outcome_summary", "")
    dq.CompleteSlot(slot, approach, outcome)
EndFunction
