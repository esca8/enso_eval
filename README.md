
# Experiment Script

**TODO(sadok): Update.**

To run the experiment script you must ensure that you have key-based authentication configured to the remote servers and that your user on these servers can use sudo without password.

To install the requirements in the client machine (this is the machine where you will run the experiment script) do:

```bash
pip3 install -r requirements.txt
```

Now you you should be able to run the experiment with:
```bash
./experiment.py <server> <number of cores> <buf size>
```

For example:
```bash
./experiment.py scotchbuild 1 8191
```
