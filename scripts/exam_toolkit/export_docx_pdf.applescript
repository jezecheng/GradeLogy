-- Formal DOCX conversion backend. Only the task-owned read-only copy is opened.
-- Do not use the active document, quit Word, or change application preferences.
on run argv
    if (count of argv) is 2 and (item 1 of argv) is "--close-task-copies" then
        set taskScope to (POSIX file (item 2 of argv)) as text
        tell application "Microsoft Word"
            set taskDocuments to every document
            repeat with taskDocument in taskDocuments
                set taskPath to full name of taskDocument
                if taskPath starts with taskScope and taskPath contains ":.docx-export-" and (name of taskDocument) ends with "_exam.docx" then
                    close taskDocument saving no
                end if
            end repeat
        end tell
        return "Task-owned copies closed"
    end if
    if (count of argv) is not 2 then error "Expected input DOCX and output PDF"
    set inputAlias to POSIX file (item 1 of argv) as alias
    set inputName to name of (info for inputAlias)
    set outputName to (POSIX file (item 2 of argv)) as text
    set ownedDocument to missing value
    with timeout of 180 seconds
        tell application "Microsoft Word"
            if exists document inputName then error "The task copy is already open; refusing to close or revert an existing document"
            try
                open inputAlias read only true add to recent files false revert false
                set ownedDocument to document inputName
                save as ownedDocument file name outputName file format format PDF add to recent files false
                close ownedDocument saving no
            on error messageText number errorNumber
                if ownedDocument is not missing value then
                    try
                        close ownedDocument saving no
                    end try
                end if
                error messageText number errorNumber
            end try
        end tell
    end timeout
    return item 2 of argv
end run
