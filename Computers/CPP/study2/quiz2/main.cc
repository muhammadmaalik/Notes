#include<iostream>

//Write a single-file program (named main.cpp) that reads two separate integers from the user, adds them together, and then outputs the answer. The program should use three functions:

//    A function named “readNumber” should be used to get (and return) a single integer from the user.
//    A function named “writeAnswer” should be used to output the answer. This function should take a single parameter and have no return value.
//    A main() function should be used to glue the above functions together.


int readNumber(){

	int x = std::cin >> "Enter first number : " ;
	int y = std::cin >> "Enter second number : ";
return x y;
}

int writeAnswer(){


	int x;
	int y;
	int answer = x + y;

return answer;
}

int main(){

	int answer;
	std::cout << " answer = " << answer << std::endl;

return 0;

}


// THis code is dog shit
