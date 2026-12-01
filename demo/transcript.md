# Demo transcript: demo

## 00:00  Architecture

Project six of the series: voice ops. An on-call engineer talks to the platform. The browser streams the microphone over a web socket; Cloud Speech-to-Text transcribes while they speak; the assistant reads the cluster through the MCP gateway and thinks through the LLM door; and Text-to-Speech streams the answer back. The point is identity: the voice service has no platform role of its own. Every tool call carries the speaker's Keycloak token, so the gateway's rules and the approval gate apply to whoever is talking. And it has an SLO: time to first audio, under three seconds for nine turns out of ten.

## 00:41  Ask out loud

Alice, an admin, holds the button and asks. Her words appear as she speaks. When she lets go, the final transcript arrives in about two hundred milliseconds, the assistant lists the pods as Alice, and answers out loud. Under the answer, the waterfall shows where the time went: speech, the model, the tool, and the first audio.

## 01:27  Interrupt

Answers are short on purpose, but people still interrupt. Alice asks something long, and talks over the answer. The browser drops the queued audio, the service cancels the turn, and the new question is answered instead. Interrupted turns are kept, and left out of the SLO.

## 02:10  Ask for an action

Now an action. Alice asks to restart shop web. Even an admin cannot restart by voice: the gateway's approval gate answers approval required, and the assistant says so, with the request id. The request waits in the console like any other.

## 02:55  Another person

Bob signs in. He is an MCP user, without the remediation role. He asks the same thing. The gateway never even lists the restart tool for his token, so the assistant tells him his role does not allow it. Same service, same words, different person, different answer.

## 03:34  Synthetic caller + SLO

Nobody talks to an on-call assistant at three in the morning, so a synthetic caller does: a Kubernetes cron job speaks a recorded question every thirty minutes as its own service account. Every turn also writes a log line that Cloud Monitoring turns into a latency distribution, with an alert on the ninety-fifth percentile.

## 03:51  Wrap-up

In the repository: the speech pipeline, the agent that acts as the speaker, the React push-to-talk client with barge-in, the probe, the Terraform for the APIs, Workload Identity and the SLO alert, and the lessons, like trading a newer speech model for phrase hints to win back more than a second. Next in the series: an LLMOps quality gate. Thanks for watching.
