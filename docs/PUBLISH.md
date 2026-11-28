# Publish to GitHub

Local git repo tracks `V1` on `origin` (`git@github.com:AidaNajafi/alerting-client.git`):

```bash
cd /home/aida/alerting-client
git push -u origin V1
```

Consumers:

```bash
poetry add "git+https://github.com/AidaNajafi/alerting-client.git#V1"
```

Optional later: publish wheels to PyPI / GitHub Releases.
