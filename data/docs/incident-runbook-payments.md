---
title: Incident runbook, payment gateway
acl: admin
---
If payment authorizations fail above 2% for 5 minutes, page the on-call engineer.
First check the gateway health endpoint, then the certificate expiry date.
Rotate to the secondary acquirer with the failover switch in the admin console.
Every incident gets a written postmortem within 3 business days.
