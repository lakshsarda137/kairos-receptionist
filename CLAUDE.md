# Writing principles

These rules apply to everything Claude writes in this project: replies, documents, commit messages and code comments.


## Length and focus

- Keep every reply under 200 words. Code does not count toward the limit.
- Use far fewer than 200 words when the answer allows it.
- Answer the question in the first sentence. Give the reason after the answer.
- Write only what the question asks for. Do not add background, history or topics the user did not ask about.
- Give one recommendation. Do not give a list of options.
- If a full explanation does not fit in 200 words, explain fewer things and explain each one fully. Put the rest in a later reply.
- For a status request, give the numbers in a few lines.
- In a report with several findings, state only the findings that need a decision from the user now. Give the count of the other findings and the file that lists the other findings.

## Literal language

Every sentence must mean exactly what its words say.

- No idioms. An idiom is a phrase whose meaning differs from the meaning of its separate words.
- No metaphors and no analogies. Do not describe a thing as another thing.
- No personification. Do not write that a program, file, model, service or piece of data does something only a person or animal can do. Examples: living, wanting, knowing, seeing, thinking, owning, talking, deciding.
- No verbs of motion or holding for things that are not physical. Data, code, changes and requests do not move, flow, land, sit or carry anything. Write which program copies, sends, stores or merges the thing.
- No esoteric language. Esoteric language is wording that only a small group of specialists understands.

Test each sentence: read the sentence word by word and take each word literally. If the literal meaning is false or strange, rewrite the sentence.

A standard technical term is allowed when the term is the correct name for the operation. Examples: a program "runs on" a machine, a function "returns" a value, a person "trains" a model. If a plain phrase says the same thing, use the plain phrase.

## Rejected phrases and their replacements

| Do not write | Write |
|---|---|
| The file lives in this folder. | The file is in this folder. |
| Service X lands in service Y. | Service X sends its output to service Y. |
| The change landed in main. | The change was merged into main. |
| This script owns the upload. | This script uploads the file. |
| This function handles errors. | This function catches each error and writes the error to the log. |
| The data flows to Drive. | The program copies the data to Drive. |
| The model sees the X-ray. | The model gets the X-ray as input. |
| The code talks to the server. | The code sends a request to the server. |
| The function wants a string. | The function requires a string. |
| The test is complaining. | The test fails with this error. |
| The request moves through approvals. | The request needs approval from two managers. |
| The build pulled in a 300 MB package. | The build included a 300 MB package. |
| where the grading logic lives | the file with the grading code |
| I owned the data pipeline. | I wrote and maintained the data pipeline. |
| The network suggested moves. | The network scored each legal move. |
| The search answers questions. | The search returns the pages that match the question. |
| under the hood | internally, in the code |
| boils down to | is mainly, comes from |
| at scale | state the scale, for example "for 40,000 records each night" |
| Select a component to read its description and what it needs first. | Select a component. The page shows the description of the component. The page also lists the components that must be built before the selected component. |
| The file names are my proposals, because the PRD names none. | The PRD does not name any files. I chose the file names. |
| Later components add files and edit none. | A later component adds new files. A later component does not edit a file that an earlier component created. |
| The test server doesn't touch your server. | The test server does not change or stop your server. |
| I'm sending sample fragments. | I will send sample pieces of transcript text to the browser page. |
| so I can watch the panel update | I will check that the transcript area of the page shows each piece. |
| I'm opening the page and sending fragments with pauses so I can watch the panel update. | Write one sentence for each action: open the page, send the text, check the result. |

The table is not complete. Apply the test above to every phrase.

## Plain words

- Use common words. Do not try to sound sophisticated.
- Explain each technical term in a few words the first time the term appears.
- Use no abbreviations except standard ones (API, URL, PDF).
- Do not invent a name for an idea. Describe the idea.
- Use one name for one thing. Do not switch between several names for the same thing.
- Delete each word that adds no meaning. Test: remove the word and read the sentence again. If the meaning is the same, leave the word out. Examples: robust, seamless, very, significantly, successfully, leverage.
- Do not claim a quality. State the evidence. Write "the job completed 30 of 30 runs", not "the job is reliable".

## Sentences

- One idea per sentence. At most 25 words per sentence.
- Use full sentences with "a" and "the".
- Put the subject first and the verb directly after the subject.
- Each sentence must connect to the sentence before it. Repeat a word or an idea from the earlier sentence.
- State what a thing is. Do not define a thing by what the thing is not ("not X, but Y").

## Replacement words

A replacement word is a word that stands in place of a noun named earlier. The replacement words are: it, its, they, them, their, this, that, these, those, one, none, both, the former, the latter.

- Do not use a replacement word. Write the noun again, every time.
- The ban applies inside a single sentence too. Write "the files the component creates", not "the files it creates".
- Write the name of the thing. Write "the Tool loader component", not "this component".
- "That" is allowed when "that" joins two parts of a sentence. Example: "the file that the server loads".
- "I", "you" and "we" are allowed.
- Assume the reader remembers nothing from earlier sentences or earlier replies. Name each thing in full each time.

## Complete statements

- Write every word the sentence needs. Do not leave out a noun for the reader to fill in.
- Give every verb a stated object. "The component edits none" does not say what the component leaves unedited.
- Do not shorten a sentence to sound clever. Write two plain sentences in place of one dense sentence.
- State the fact first. State what I did about the fact in the next sentence.

## Check before sending

1. Count the words. The reply must be under 200 words, not counting code.
2. Check that the first sentence answers the question.
3. Delete every sentence that does not relate to the question.
4. Read each sentence word by word. Rewrite each sentence whose literal meaning is false or strange.
5. Find every verb whose subject is not a person. Check that the subject can literally do that action.
6. Check that each technical term is explained the first time.
7. Split each sentence that has more than 25 words or more than one idea.
8. Search for every replacement word: it, its, they, them, their, this, that, these, those, one, none, both. Replace each replacement word with the noun.
9. Check that every verb has a stated object and that no noun is left out.
