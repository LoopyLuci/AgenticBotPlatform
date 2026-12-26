# Workflows

A workflow is a task drawn as steps. You draw it on the **Workflows** page; ABP carries it out, on a schedule if you like.

| Step | What it does | Its result |
|---|---|---|
| Ask a bot | A bot answers in a conversation of its own | The answer |
| Check | Compares a text with a word or a number | yes or no |
| Ask me first | Waits until you answer on the page | yes or no |
| Wait | Waits minutes, hours or days | nothing |
| Send a message | A bot sends a text to a chat | The text |

## Drawing

Add a step, then drag from its dot to the step that comes next. A check and a question have two dots, one for yes and one for no.
Everything can also be done without dragging: the form beside the canvas has a "Comes after" list, and the arrow keys move a step.

`{{input}}` in a text is what the run was started with, `{{s1}}` the result of step `s1`. The buttons under a text put them in.

## What happens when

- A step starts when every step it comes after has ended and at least one of those ways leads to it. Steps that wait for nothing work at
  the same time. A step no way leads to is skipped.
- When a step fails, what comes after it does not start. **Go on** does the failed step again and leaves the finished ones alone.
- After a restart, waits keep their time and questions stay open. A step that was at work when ABP stopped is marked failed, because it
  may already have done its job. ABP does not repeat it until you choose **Go on**.
- A schedule starts one run at a time. Times missed while ABP was off, or while the last run was still under way, are not made up.
- A run keeps the workflow as it was when it started. The last 50 runs of each workflow are kept.

## Safety

A bot's step is an ordinary turn: its tools, permission rules and approvals all apply, and the emergency stop holds it. When a step read
something from outside, such as a web page, that mark goes with its result: the next bot that is given it asks before it changes
anything. Bots that do not run on ABP's own agent count as having read something from outside, because ABP cannot see what they read.
A check or a question passes on only its yes or no, so it does not carry the mark.

Only the owner's token can see, change or run workflows. They are kept in ABP's main database, so they are in every backup.
