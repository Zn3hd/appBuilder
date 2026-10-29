import logging
from workbench.diagnostics import classify_failure
from workbench.correction import CorrectionController
from workbench.sandbox import SandboxTestResult
from workbench.generation import GenerationService
from test_release_gates import Agent


def test_diagnostics():
    assert classify_failure('failed', 'ModuleNotFoundError: No module named x').category == 'import_error'
    assert classify_failure('failed', 'AssertionError: wrong').category == 'assertion_failure'
    assert not classify_failure('not_run', 'Docker unavailable').repairable
    assert not classify_failure('timed_out', 'timed out').repairable


def test_controller_stops_repeated_failure():
    controller = CorrectionController(3)
    failure = classify_failure('failed', 'AssertionError: wrong')
    assert controller.should_repair(failure, 0)
    assert not controller.should_repair(failure, 1)


def test_runtime_repair_and_history(tmp_path):
    class RepairingAgent(Agent):
        def generate_json(self, system_prompt, user_prompt):
            if 'code generator agent' in system_prompt:
                self.generations += 1
                value = 'fixed' if self.generations > 1 else 'broken'
                return {'summary': 'Generated', 'files': [{'path': 'main.py', 'content': f"print('{value}')\\n".replace('\\n','\n')}]}
            return super().generate_json(system_prompt, user_prompt)
    agent = RepairingAgent()
    service = GenerationService(tmp_path, agent, logging.getLogger('phase2'))
    service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(
        status='passed' if 'fixed' in files['main.py'] else 'failed',
        summary='passed' if 'fixed' in files['main.py'] else 'assertion failed',
        output='' if 'fixed' in files['main.py'] else 'AssertionError: expected fixed',
    )
    run_id = service.create_run([('requirements.md', b'Build a runnable local Python application for users to check their notes. Include useful errors, basic validation, a README, and automated verification of the expected output.')], None, 'Local Python')
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result['status'] == 'complete', result.get('error')
    assert result['verification_status'] == 'verified'
    assert result['runtime_repair_history'][0]['outcome'] == 'verified'
    assert agent.generations == 2
