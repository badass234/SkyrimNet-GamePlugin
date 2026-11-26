Scriptname skynet_QuestAdapter extends Quest
{Safely bridges Class B side/radiant quests onto alternative peaceful, bribe, or intimidate outcomes with marker progression.}

Function Maintenance()
    ; Kept stateless; queries runtime quest state via PO3_SKSEFunctions
EndFunction

Bool Function IsProtectedEditorID(String asEditorID)
    If asEditorID == ""
        Return True
    EndIf
    If StringUtil.Find(asEditorID, "skynet_") == 0
        Return True
    EndIf
    If StringUtil.Find(asEditorID, "MQ") == 0 || StringUtil.Find(asEditorID, "CW") == 0 || StringUtil.Find(asEditorID, "DA") == 0
        Return True
    EndIf
    If StringUtil.Find(asEditorID, "DLC1MQ") == 0 || StringUtil.Find(asEditorID, "DLC1VQ") == 0 || StringUtil.Find(asEditorID, "DLC2MQ") == 0 || StringUtil.Find(asEditorID, "DLC2RR") == 0
        Return True
    EndIf
    If StringUtil.Find(asEditorID, "DB0") == 0 || StringUtil.Find(asEditorID, "DB1") == 0 || StringUtil.Find(asEditorID, "TG0") == 0 || StringUtil.Find(asEditorID, "MG0") == 0 || StringUtil.Find(asEditorID, "C0") == 0
        Return True
    EndIf
    Return False
EndFunction

String Function DescribeAssociatedQuests(Actor akTarget)
    If !akTarget
        Return ""
    EndIf
    Quest[] quests = PO3_SKSEFunctions.GetActiveAssociatedQuests(akTarget, True)
    If !quests || quests.Length == 0
        Return ""
    EndIf
    String summary = ""
    Int i = 0
    While i < quests.Length
        Quest q = quests[i]
        If q && q.IsRunning()
            String qName = q.GetName()
            If qName == ""
                qName = PO3_SKSEFunctions.GetFormEditorID(q)
            EndIf
            If qName != ""
                If summary != ""
                    summary += "; "
                EndIf
                summary += qName + " (stage " + q.GetCurrentStageID() + ")"
            EndIf
        EndIf
        i += 1
    EndWhile
    Return summary
EndFunction

Bool Function TryResolveAssociatedQuests(Actor akTarget, String asApproach, String asPlayerLine)
    If !akTarget
        Return False
    EndIf

    Actor player = Game.GetPlayer()
    Bool advancedAny = False

    ; Strategy 1: If peaceful/bribe/intimidate succeeds and target holds Quest Items,
    ; transfer them cleanly so Skyrim's native OnItemAdded updates stages and compass markers.
    If asApproach == "peaceful" || asApproach == "bribe" || asApproach == "intimidate"
        Form[] qItems = PO3_SKSEFunctions.GetQuestItems(akTarget, False, False)
        If qItems && qItems.Length > 0
            Int k = 0
            While k < qItems.Length
                Form item = qItems[k]
                If item
                    Int count = akTarget.GetItemCount(item)
                    If count > 0
                        akTarget.RemoveItem(item, count, True, player)
                        advancedAny = True
                    EndIf
                EndIf
                k += 1
            EndWhile
        EndIf
    EndIf

    ; Strategy 2: Inspect active non-protected quests involving this actor and advance Class B linear stages.
    Quest[] quests = PO3_SKSEFunctions.GetActiveAssociatedQuests(akTarget, False)
    If quests && quests.Length > 0
        Int i = 0
        While i < quests.Length
            Quest q = quests[i]
            If q && q.IsRunning() && !q.IsCompleted()
                String edid = PO3_SKSEFunctions.GetFormEditorID(q)
                If !IsProtectedEditorID(edid)
                    Int[] stages = PO3_SKSEFunctions.GetAllQuestStages(q)
                    If stages && stages.Length >= 2 && stages.Length <= 10
                        Int cur = q.GetCurrentStageID()
                        Int nextStage = -1
                        Int s = 0
                        While s < stages.Length
                            Int st = stages[s]
                            If st > cur && st < 200 && (nextStage < 0 || st < nextStage)
                                nextStage = st
                            EndIf
                            s += 1
                        EndWhile
                        If nextStage > cur
                            q.SetStage(nextStage)
                            q.SetActive(True)
                            advancedAny = True
                        EndIf
                    EndIf
                EndIf
            EndIf
            i += 1
        EndWhile
    EndIf

    If advancedAny
        SkyrimNetApi.RegisterPersistentEvent( \
            "Альтернативное решение (" + asApproach + ") с " + akTarget.GetDisplayName() + " продвинуло задание: «" + asPlayerLine + "»", \
            player, akTarget)
    EndIf
    Return advancedAny
EndFunction
