#include<iostream>

int main(){

	char op;
	double num1;
	double num2;
	double result;

	std::cout << "************* CALCULATOR 1.0 ************" << std::endl;

	std::cout << "Enter Operation ( + - / *) :  " << std::endl;
	std::cin >> op;

	std::cout << "Enter Number#1 : " << std::endl;
	std::cin >> num1;

	std::cout << "Enter Number#2 : " << std::endl;
	std::cin >> num2;

	switch(op){
	case '+':
		result = num1 + num2;
		std::cout << "Result : " << result << std::endl;
		break;
	case '-':
		result = num1 - num2;
		std::cout << "Result : " << result << std::endl;
		break;
	case '*':
		result = num1*num2;
		std::cout << "Result : " << result << std::endl;
		break;
	case '/':
		result = num1/num2;
		std::cout << "Result : " << result << std::endl;
		break;
}

return 0;

}
