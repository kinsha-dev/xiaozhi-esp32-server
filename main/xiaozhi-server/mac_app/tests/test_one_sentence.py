from plugins_func.functions import mac_control as mc


def test_spoken_results_are_one_sentence():
    assert mc._two_sentences("Opened Calculator. It shows 84. Then I closed it.") == "Opened Calculator."
    assert mc._two_sentences("") == ""
