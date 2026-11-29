# Independent EV planning progress

Status: Accepted
The user withheld EV-A014 implementation handoff. Shared dashboard behavior is in [Frontend](../specifications/FRONTEND.md).

Advance elapsed time, stage and terminal success/error in a small independent indicator while protected content is selected, a dialog is open or a graph is engaged. Preserve selected text, input focus, dialogs and click-target identity. Avoid broad rerenders for a timer update. The existing fake-DOM reproduction establishes a possible mechanism. The installed freeze cause remains unverified.

Test 45 s active to 87 s completion/error under each interaction lock, unlocking and subsequent runs, disposal and actual polling/request errors. Keep planner/control/permission behavior and budgets outside this UI scope.
