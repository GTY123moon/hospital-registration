from django.test import SimpleTestCase
from unittest.mock import patch
from django.test import RequestFactory


class PreAssessmentViewGuardTests(SimpleTestCase):
    """预问诊视图未登录守卫：匿名访问跳转登录页（不连库）。"""

    def setUp(self):
        self.factory = RequestFactory()

    def test_form_view_anonymous_redirects(self):
        from accounts import views
        with patch('accounts.views._current_patient', return_value=None):
            req = self.factory.get('/accounts/appointments/101/pre-assessment/')
            resp = views.pre_assessment_view(req, 101)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp.url)

    def test_detail_view_anonymous_redirects(self):
        from accounts import views
        with patch('accounts.views._current_patient', return_value=None):
            req = self.factory.get('/accounts/appointments/101/pre-assessment/detail/')
            resp = views.pre_assessment_detail_view(req, 101)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp.url)
