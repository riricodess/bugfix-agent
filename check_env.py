import sys
from data import load_tasks
from run_task import prepare_repo, setup_docker, make_docker_runner, build_test_args

task = load_tasks()[int(sys.argv[1])]
path = prepare_repo(task)
setup_docker(path, task)
passed, output = make_docker_runner(task)(path, build_test_args(task))
print("Tests passed WITHOUT any fix:", passed)
print(output[-2500:])